# MiniMax H3 Director Workbench

Add **MiniMax H3 Director Workbench** to plan a film and render its segments in order. Connect its `prompt`, `video_settings`, and `resources` outputs to the matching inputs on **MiniMax H3 Hybrid to Video**.

To use a single setting elsewhere, also connect `video_settings` to **MiniMax H3 Unpack Video Settings**. Its `length` output gives the selected segment's generation frame count before trimming. Select **masked** hold and enable **Geiru drop** on Motion Context. Director budgets a 17-frame tail cut on every segment.

## Plan the Film

1. Open **Film Setup** (or **Set up the film** on an empty sequence) to write the **Film Requirements**. Use your own format, including Markdown, for the story, required events, exact words, or continuity instructions. Set the canvas size in megapixels and use the two sliders to choose a generation range within 5–15 seconds per segment. Enter an optional runtime target in minutes, including fractional minutes. The plan can run shorter or longer to give the action and dialogue the time they need.
2. Open **Asset Library** to add images, videos, or audio and give each asset a note. Mute an asset to keep it in the library and exclude it from planning. Drag an asset by its handle to reorder the library, or focus the handle and press the up or down arrow key. Each asset keeps its notes and segment bindings when moved. Select its thumbnail to edit the default crop or clip. For video, choose whether to include its soundtrack.
3. Choose **Plan the film**. The selected agent prepares the outline, continuity decisions, requirement coverage and segment prompts. For API or local generation, review the inputs and approve each proposed stage. Planning and refinement each have up to 60 minutes from the first call.
4. Compare the submitted requirements with the coverage the Director identified, the segments that cover each item, and the estimated runtime. Apply the plan in one edit. To change the whole sequence, edit **Film Requirements** and choose **Replan the film**. Undo restores the previous plan. If a plan exceeds the agent budget, reduce the brief or the requested scope and try again.
5. A film-wide writing skill applies to all segments except those with a locked choice. Automatic selection records the skill and its reason for each segment.

To start over, open **Film Setup**, choose **Clear all segments**, then confirm with **Clear segments**. The next plan starts from your film requirements, settings and asset library. Clearing removes all segments, prompts, the outline, continuity decisions, requirement coverage and render records from the workflow. It also discards pending drafts and cancels active planning or revision. One workflow Undo restores the applied plan, selection and render records. Previously rendered files stay on disk.

A shot change can happen within a segment. For example, if a character has no visual reference, Director can keep a cutaway and the character’s return in one generation. It can then place the boundary where the character is recognizable in the final frames that Motion Context carries into the next segment. A matching visual reference bound to the next segment can also establish the character’s appearance after a hard cut.

A film can contain up to 128 segments and 256 library assets. The saved film document is limited to 1 MiB. Each structured agent result is limited to 256 KiB of UTF-8 text, including all prompts and planning fields. The bundled writing skills' 7000-character prompt limit applies separately to each segment, before JSON escaping. The with-ref 350–500-word target applies to each prompt's detailed description. The provider’s context and output limits can be lower.

## Choose an agent and review calls

Open **Agent settings** to configure a Chat Completions profile, choose an installed local generator or set up Codex or Grok. Both Workbenches share [agent setup and recovery instructions](../ArisuMiniMaxH3PromptWorkbench/en.md#agent-setup). A normal Run uses the selected finalized segment without contacting an agent.

For API and local generation, check **Review inputs** before approving. An API receives the film context and the listed writing documents and media. A local model runs on this ComfyUI server and waits its turn on the queue. Inspect any reduced frame sampling. Render settings and source media stay unchanged.

Planning starts with one outline call. Once Director validates the outline, **Review changes** shows the writers, skills and images for the proposed sequence. Allow one further call per segment. For example, seven segments need eight calls in total on the first attempt. The **Call limit** covers the whole job. Costs are approximate and depend on the configured rates. A segment revision normally takes one call.

Open **Review Draft → Activity** to follow each API call and retry. Activity shows any reasoning the provider shares. Expand **Agent response** to read the reply. Only validated replies contribute to the film draft.

A review expires after five minutes. **Cancel job** discards work in progress. If a writer fails, **Review retry** lets you authorize an additional attempt at that segment and resume in order. Earlier successful steps stay with the active job. An interrupted remote request may still incur a charge. If the job expires, the selected profile changes or an input file is replaced, generate again. Only a complete, validated draft can be applied. Your current film remains editable throughout.

If Director reports an outdated agent image, open **Agent settings**, select the named provider, and click **Update CLI** before planning or refining a segment.

If Grok fails during planning or refinement, open **Generation Results → Activity** and expand **Grok result details**. Check the failure category, HTTP status and recognized error code when available. Workbench hides raw error messages to protect private inputs.

For HTTP 403, check `reason`. A value of `permission` means Workbench could not identify why Grok denied the request. If Grok reports `content_policy`, review the film brief, segment instructions, assets and writing skill. For `subscription` or `model_access`, check whether your plan includes the selected model.

For longer briefs and plans, open **Agent settings → Grok Build → Context window (tokens)**.
Keep **Model default** or choose a larger window offered by the selected model.
This setting applies to both film planning and segment refinement.

## Review a Segment

The **Sequence** cards show each segment’s intent, timing, transition, asset count, and render status. Click a card to select that segment for rendering. Click **Edit** on any card to edit that segment, or **Edit Segment** below the sequence to edit the current selection. Use **+ Add** to write a segment manually. **Prompt** holds the finalized text and any rendered footage. **Direction** holds the intent, timing, transition, opening and closing states, and sequence order. **Assets & Skill** holds the bound assets and writing skill. Edits are saved as you work. Use the arrow keys to switch focused tabs; close the dialog, choose **Done**, or press Escape to return to the cards. Library assets are available to the director during planning. Only the current segment’s bindings are sent to Hybrid. Select a bound thumbnail to override the crop or clip interval for that segment. Video bindings also have a segment soundtrack setting.

Prompt tags follow the segment’s input order. For example, `<Picture 1>` refers to the first numbered picture for the selected keyframe tag setting. A saved stable tag such as `<Picture:umbrella>` follows the asset with ID `umbrella` as bindings move. A draft that refers to a video preview uses the source video's library ID. If you mute, remove, or replace a source before applying a draft, **Review Draft** identifies the affected segment. Unmute or restore the submitted source to apply that draft, or generate a new one with the current library.

To revise one segment, select it and open **Revise Prompt**. Describe the change for that segment and choose **Refine current segment**. The Director reads the whole plan and uses this request for the selected segment only. For a continuation, Director verifies the previous take’s saved video and samples its final seconds on the CPU. These stills remain available for revision if you remove the latent. If the video is missing or cannot be read, Director uses the film plan alone. The draft review shows which context it used. You can describe any sound you heard or want to change in the same request. The agent receives still images and text. Review the proposed replacement before applying it. Neighbor suggestions are advisory.

## Render and Resume

To use the render controls, connect one Motion Context Load Latent to Motion Context. Feed Hybrid’s conditioning and latent into Motion Context. Connect Motion Context’s `conditioning` and `latent` outputs to SelfLift. A **SamplerCustomAdvanced** can take that latent and a **Basic Guider** built from the same conditioning. Connect the sampled latent to Motion Context Save Latent and to both VAE decoders. Feed the decoded picture and sound through Motion Context Trim. Connect Motion Context’s `trim_frames` and `geiru_drop` outputs to the corresponding Trim inputs. Set Trim and Create Video to 24 fps and connect both trimmed outputs to Create Video. Connect Create Video to **Save Video** or **Save Video Segment**. When several savers follow Create Video, choose a **Video saver for renders**.

Motion Context and the sampler can live in a subgraph. The optional previous latent and `trim_frames` inputs on SelfLift help reconstruct the carried picture at low resolution. Bypass H3 Join Match when using masked hold. Connect Motion Context's `trim_frames` and `geiru_drop` to Save Latent's `pin_frames` and `geiru_drop`, respectively. Connect the finalized prompt to the saver's `prompt` input to record the text with the take. Director runs **Motion Context Save Latent** and the selected video saver in the same render.

The generation range applies to requested seconds. Set both sliders to the same value to request a fixed duration. The backend converts each request to frames at 24 fps and aligns it upward on the H3 grid. For example, 15 seconds produces 362 frames (about 15.08 seconds). A continuation cuts its carried overlap from the start of the picture and soundtrack. Every segment, including a cut, also loses its last 17 frames. A 362-frame continuation with 22 frames of overlap then delivers 323 frames. The timeline, planning prompts and saved take revisions account for this cut. Keep complete dialogue and required actions within the delivered frames.

Motion Context's masked hold requires the carried picture and sound each to occupy less than half the incoming latent. The carried sound spans the overlap and the predecessor's 17-frame tail. For a 124-frame segment, 22 or 39 frames of overlap fit. A 56-frame overlap needs at least 158 sampled frames. Plan the opening from the predecessor's closing framing even before a take exists. Allow the carried sound to hand over before introducing new speech, and keep any essential closing pose visible before the tail cut.

Each take gets its own directory, which holds its video and its latent. With **Save Video**, or with a blank project on **Save Video Segment**, that is `arisu_director/<take id>/` under the ComfyUI output directory. With a project `P` on **Save Video Segment** it is `P/director/<take id>/`, beside the project's other videos, and the take is published with a record that **Assemble Video** can list. Director reads the project before the run, so type it on the saver or build it with **Path Builder**, string primitives, or **Concatenate Text**. In that directory, **Save Video Segment** writes `clip.mp4` and **Motion Context Save Latent** writes `clip_00001.safetensors`. Each segment keeps its own UUID when moved or edited. Assemble Video groups rerenders by this identity and shows the segment number alongside a still. Changing the project affects later renders. Earlier takes stay where they were saved and remain usable.

**Render current segment** renders the selected segment. **Render remaining segments** works forward from the selection and checks completed takes before submitting another generation. Stopping lets the current render finish. A continuation needs a current predecessor take with both its video and latent in the recorded UUID directory. A card that shows **Latent removed** still has its footage for playback, revision and assembly. Render that segment again to restore its latent before rendering a continuation.

A saved continuation whose render record predates hold-mode tracking shows **Needs rerender**. Its video remains available for playback and assembly. Render it again to resume that chain. Existing hard cuts can still serve as predecessors.

Save the workflow to keep the applied film, library, segment selection, and render records. Keep the corresponding rendered videos and latent files under the ComfyUI output directory to resume. Planning drafts and agent activity live in the open workflow. A normal ComfyUI Run emits the selected segment’s finalized outputs. Use the Director render buttons to record takes for later segments.
