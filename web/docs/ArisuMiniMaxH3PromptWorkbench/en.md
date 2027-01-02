# MiniMax H3 Prompt Workbench

Draft a MiniMax H3 prompt with a local model, a compatible API, Codex or Grok. Review the draft and send the
finalized text downstream. **A normal Run only returns Finalized prompt.** It
does not contact an agent, load motion context, or prepare references.

## Editing and generation

1. Write Finalized prompt directly, or select an agent and skill on the left.
2. Connect Video Settings and Resource Studio bundles, or advertise them.
   Reference notes follow active references; keyframes need no notes.
3. Add trigger words and shot requirements, then click **Generate prompt**. For API and local models, review the prepared inputs and approve generation.
4. Open **Generation results → Output prompt** to review or edit the result, then
   **Apply to Workbench**. Or choose **Apply output** on the node. Applying replaces
   Finalized prompt as one undoable edit; closing the dialog leaves it unchanged.

Explicit bundle wires can cross subgraph boundaries. Use a separate Workbench for each context
when a subgraph is instantiated more than once.

Generation prepares only the selected dependency graph. It never queues a
downstream sampler or save node. Generate captures the current contexts once. Editing video
settings, Resource Studio, Workbench fields, connections, or Finalized prompt does not cancel
the job or clear its results. Those edits affect the next Generate. Contexts, finalized output,
and the generation job are independent. You can save a voice analysis or edit a reference note independently of applying a draft.
Apply replaces the current finalized text even when the contexts have changed; Undo restores
that text. A result matching Finalized prompt is shown as Applied.

Generation and results survive Undo/Redo and switching between open workflow tabs. Cancel,
deleting the Workbench node, closing/replacing its workflow, or leaving the page releases the
job. Imported and duplicated workflows start with no generation state.
One generation runs at a time. Queuing and preparing inputs have a shared ten-minute limit.
Generation has a 60-minute limit starting with the first call. Docker builds have a thirty-minute deadline.
Cancellation affects this job; it does not interrupt unrelated ComfyUI work.

## Motion Context

Connect **H3 Motion Context Load Latent** to `context_latent` and its video VAE
to `vae`. Both sockets are required to enable Motion Context. The section opens
automatically when both are connected; click **Motion context** to expand or
collapse its controls. The **Enable motion context** checkbox at the right of the header
defaults to on and is available only when both sockets are connected. Clicking the checkbox
does not expand or collapse the section. Switch it off for a
first clip without disconnecting either wire. The Workbench keeps the motion settings for the next continuation.

**Generate prompt** reads the Load Latent `clip_index` before it queues motion preparation.
Use a fixed integer from **0** to **9999**, or connect an integer source through an optional Reroute.
Supported sources include the following nodes.

- **Motion Context Clip Index** supplies the previous clip on `load_index`. For clip 7, it loads slot 6.
- **Int** (`PrimitiveInt`), **Primitive** and the integer constants from KJNodes, ComfyUI-Various, Easy Use and Crystools supply a single value.
- **Math Expression** (`ComfyMathExpression`) supplies its **INT** output. Use integer inputs, parentheses and `+`, `-`, `*`, `/`, `//` or `%`.
  For example, connect **Int** to `a` and enter `a - 1`. Functions and powers are unsupported.
- **Video Settings** and **Video Settings (Upscale)** supply integer dimensions and frame counts.

If the index depends on an unsupported node, **Generate prompt** stops before queueing.
Use a fixed index or disable motion context for that request. Normal rendering keeps the original connection for dynamic indices.

Settings and reference preparation run on CPU. Motion preparation joins the ComfyUI queue for VAE decoding after earlier jobs finish. Local text generation also runs on the queue. Workbench uses separate execution caches to preserve video cache entries. Memory pressure, model offloading, and changes to the video workflow
can still cause reloads or recomputation.

- Load index **0** returns no previous context: the first clip needs no VAE decode.
- The agent sees the previous clip’s last delivered frame and one still every half second going
  back through its last five seconds. Workbench assumes Motion Context will trim 17 frames from the end
  of every clip, including the first. It samples the previous clip up to that cut and plans dialogue
  and action to finish before the current clip’s cut. Enable Geiru drop on Motion Context to match.
  Workbench prepares the stills from earliest to latest,
  up to ten in total. Shorter clips supply fewer stills. When Save Latent records the predecessor's
  `pin_frames`, Workbench also skips that many frames at its start. Older latents without that
  metadata can include repeated opening frames among the earliest stills.
- Set Motion Context to **masked** with **Geiru drop** enabled. Connect its `latent` output to the sampler,
  and its `trim_frames` and `geiru_drop` outputs to both Trim and Save Latent (`pin_frames` and `geiru_drop` on the saver).
- Set **Video Frames** to match the render's **context_length**. In the MiniMax H3 example, that control is on **Sampling**.
  The supported overlaps are **5, 22, 39, or 56** frames at 24 fps.
  Prompt timestamps include that overlap regardless of how many stills the agent sees.
  For example, at 22 frames, a beat one second after the join is about 1.92 seconds
  into the prompt timeline.
- Connect the prompt used by Hybrid to the `prompt` input of **H3 Motion Context Save Latent** when rendering each clip.
  **Generate prompt** reads the recorded text from the previous clip selected by **Load Latent**.
  The agent uses it for names, unfinished actions, camera direction and intended sound. The actual tail frames establish the opening picture.
  A clip saved without a prompt still supplies its tail frames.
- Describe the new action and any change of sound in **Requirements**. For example, ask to fade out the piano as the door opens.
  The masked hold carries the predecessor's sound through its original end, 17 frames beyond the picture join.
  With a 22-frame overlap, allow the first 39 sampled frames for that handoff before starting new dialogue.
  The agent receives stills and text. Its opening follows the last delivered picture, including when a first keyframe is bound.

## Writing skills

The bundled **with-ref** writer produces six fields for Ref2VA or Hybrid. **no-ref** produces three fields for T2VA, I2VA, FL2VA or L2VA. Workbench checks their fields and 7,000-character limit per clip. The same writer works in two modes across Docker, API and local models.

Both writers use the full official MiniMax H3 [base guide](https://github.com/MiniMax-AI/MiniMax-H3/blob/main/skills/h3-prompt-writing/references/base-en.txt) for shots, camera movement, dialogue and sound. **with-ref** also uses the [full-reference guide](https://github.com/MiniMax-AI/MiniMax-H3/blob/main/skills/h3-prompt-writing/references/ref-en.txt) for the six fields and media labels. Workbench supplies local copies on every writing call, including segment revisions. The guides count toward the context limit and can increase API costs. Check **Review inputs** before approval.

- With `workbench` set to `prompt`, the writer analyzes the supplied media, decides how to stage the action and writes one clip. Use the numbered slots in `hybrid_tags`. Only a Prompt continuation can include `motion.previous_prompt`.
- With `director.task` set to `write`, the writer follows the approved segment, its assigned references and the adjacent story beats. Use stable library IDs such as `<Picture:coat>` for bound media. A continuation follows the segment's transition, even when there is no footage yet.

Administrators can add `user/__arisu_nodes/skills/writing/<name>/SKILL.md` with instructions for both modes. Keep each guide and any local text references in its own folder. Return one complete prompt in a single text fence. Custom writers can define their own fields. To let the director choose a writer automatically, add a sibling `director.json` with a short `purpose`, `characteristics` and an `inputs` array of supported roles (`first`, `last`, `image`, `video`, `audio`). Use `[]` for text only. Manual choices work without this file.

### Select documents by task

Add an optional `workbench.json` beside `SKILL.md` in a custom writer or [director](../ArisuMiniMaxH3DirectorWorkbench/en.md#director-documents) folder. This file selects documents for Codex, Grok, API profiles and local models. Keep `director.json` for automatic writer selection.

This writer uses shared rules, separate instructions for each Workbench and two conditional documents.

```json
{
  "version": 1,
  "common": ["references/base.md"],
  "tasks": {
    "prompt": ["references/prompt.md"],
    "write": ["references/director.md"]
  },
  "conditions": {
    "revision": ["references/revision.md"],
    "motion_context": ["references/motion-context.md"]
  }
}
```

Workbench reads each selected document once, in the following order.

1. `SKILL.md` always comes first. Keep the instructions that apply to all tasks here.
2. `common` applies to every call for this skill.
3. `tasks` selects `prompt` for a standalone prompt or `write` for a Director segment. Directors use `plan`, `refine`, `revise` and `review`.
4. `revision` applies when a writer revises a segment, even if its original prompt is empty.
5. `motion_context` applies when the assignment has a nonzero overlap, even before the previous take exists.

Only `version` is required. An omitted task adds no documents. Common and applicable conditional rules still apply. For example, a new standalone prompt without motion uses only `SKILL.md`, `base.md` and `prompt.md` above.

Links in selected text do not add documents. An unlisted `examples.md` stays out of the model input even if `SKILL.md` links to it. The link text remains visible. API and local calls include the selected texts. Each CLI container receives only the selected documents and must read them all through MCP.

Use UTF-8 JSON with unique keys and version `1`. List plain `.md` or `.txt` paths relative to the skill folder. Use `/` between folders. Avoid absolute paths, `..`, URL encoding and symbolic links. Invalid configuration or a missing required document stops generation. Workbench never switches to recursive selection on a configuration error.

Each call can select up to 128 documents including `SKILL.md`. Keep `workbench.json` and each document within 1 MiB. The 16 MiB limit for the skill folder includes unused files. Director preparation allows 32 MiB for the director and eligible writer snapshots together.

**Without `workbench.json`**, Workbench follows local `.md` and `.txt` references recursively from `SKILL.md`. It checks the referring document's folder first, then the skill folder. A short name in the text such as `cast.md` can also refer to `references/cast.md`. Director paths such as `writing/2/SKILL.md` in example text do not select additional documents.

## Agent setup

Open **Settings → Arisu Nodes → Prompt Workbench → Agents** or the node’s **Setup** shortcut.
Both Workbenches use these server settings. Use them only on a ComfyUI installation shared with trusted users.
You can always edit and run finalized text without an agent.

### API Profiles

1. Select **API Profiles → Add profile**. Enter a display name, the public HTTPS base URL including any path prefix, and a relative **Chat path** such as `chat/completions`. The service must support OpenAI-compatible Chat Completions. Redirects and private network addresses are blocked.
2. Choose **None**, **Bearer token** or **API key header**. For a named header, enter its name. Supply the key in **API key** only. The server stores keys separately from settings, in private, unencrypted files under `user/__arisu_nodes/`. Protect that directory and its backups. A duplicate needs its own key. Changing either destination or authentication detaches the old key.
3. Enter the exact **Model ID**, context window, output limit and request limit in bytes (up to 64 MiB). For visual tasks, enable **Send images** and specify the image count and supported formats (WebP, PNG or both). Leave it off for text-only models.
4. Set **Requested tokens**, choose the supported token parameter (`max_tokens` or `max_completion_tokens`) and set the timeout. Reasoning and the visible reply can share this token budget. Leave **Reasoning effort** at **Model default** to omit `reasoning_effort`, or choose a level the model supports. Selecting `none` explicitly asks the provider to disable reasoning. Choose **Fenced JSON**, **JSON object** or **Strict JSON Schema** for Director. Enable streaming or supply temperature, Top P or seed only when supported.
5. For cost estimates, enter a currency code and input and output prices per million tokens. The effective date is optional. Choose **Save profile**. If you supplied a relative **Models path**, reopen **Edit** and choose **Fetch models** for suggestions. You can always type the model ID yourself.
6. **Test** shows the saved token budget and reasoning effort before you confirm one synthetic text request. This request can incur charges up to the configured output budget plus input costs. Saving a profile alone sends nothing to the endpoint. Select the saved profile in either Workbench. If a selection is unavailable or cleared on import, choose it again.

**Timeout (seconds)** defaults to 120 and applies to each API call, including **Test**. With **Stream responses** on,
Workbench must send the request and receive the response headers within that time. During generation, each block of
incoming data resets the timer, including reasoning and keepalives. During **Test**, only text or reasoning resets
the timer so keepalives alone cannot block other jobs. With streaming off, the timeout covers the entire request
and reply. In both modes, Workbench allows up to 15 seconds of the timeout to connect.

Each generation has a 60-minute limit from the first call, including later approvals and retries.
An API profile test has its own 60-minute limit.

If the test reports a connection but the reply reached the token limit, the provider accepted the request.
It may have spent the entire budget on reasoning. Increase **Requested tokens** or lower **Reasoning effort** if supported.
Save the profile and start a new generation to use the new settings. Neither Workbench accepts a truncated reply as a draft.

During generation, open **Generation Results → Activity**. In Director Workbench, open **Review Draft → Activity**.
Each API call shows any reasoning the provider shares in `reasoning_content`. Expand **Agent response** to read the reply.
With **Stream responses** enabled, the text updates as it arrives. Otherwise it appears when the call completes.
Only the validated reply contributes to the draft. Once a call exceeds 2 MiB of reasoning, Activity stops updating
that reasoning preview and continues to show the answer. If Activity fills up, generation continues without further previews.

Workbench accepts up to 64 MiB per API stream, including the metadata repeated in each event. Each event can contain
up to 512 KiB of data. A non-streaming JSON response or model list can be up to 2 MiB. In either mode, the assistant
answer can contain up to 512 KiB of UTF-8 text. Director also limits each structured result to 256 KiB.

If a stream exceeds 64 MiB, try turning off **Stream responses** or lowering **Reasoning effort**. Save the profile
and start a new generation. **Approve retry** repeats the failed call with the original settings and may incur another charge.

### Audio Analysis

You can write with speaker notes alone. Add a standalone audio clip in Resource Studio and identify the speaker in **Reference Notes**. For example, write “This is Mei’s voice” and ask for “Mei shouts ‘Run!’ in panic” in **Requirements**. A calm sample can supply a voice for a new line. The bundled guides leave the words and performance to the new scene. Select a clean sentence from one speaker. Trim different speakers separately.

To get suggested voice traits, open **Settings → Arisu Nodes → Prompt Workbench → Agents → Audio Analysis**. Both Workbenches use this list. Add a public HTTPS Chat Completions service and model that accept WAV through `input_audio` and return a single JSON object. Enable **Stream responses** only if the service supports streaming structured replies for audio. Streaming is off by default. Choose `json_object` or strict `json_schema`, the model's token parameter and the service limits. Use `auto` or a language hint such as `zh-CN`. Set the optional currency and price per minute to estimate audio costs. Missing rates mean the cost is unknown. Check the provider's billing and retention terms before sending recordings.

Choose **Save profile**. Saving sends no audio. To check a ready profile, click **Test** and review the destination, model and limits. **Run test** sends one second of synthetic silence as a WAV file with the usual analysis instructions. Workbench sends no workflow recordings or notes and saves no analysis result. Click **Cancel** to stop waiting. The service may still charge for a request it has received.

The test checks WAV input and the structured reply. A valid `no_speech` result is expected for silence. The test cannot measure how accurately the model describes a voice. If the test exceeds **Request limit (bytes)**, Workbench shows the required size before sending anything. Raise the limit only if your service supports that size. If the reply is cut short, increase **Output limit (tokens)**. Save changes before testing again.

1. Open **Audio Analysis** next to **Prompt Direction** on the node. Select an **Audio service** and click **Analyze audio**. Each node remembers its service when you save the workflow. Reselect the service after importing the workflow or duplicating the node. You can analyze clips before choosing a writer or entering requirements. Analysis leaves your draft and finalized prompt intact.
2. In **Review audio**, check the destination, model, clip ranges and estimates. **Upload** starts checked for each eligible clip. Uncheck any clips you do not have permission to send. Choose **Approve upload** to send the checked clips. To skip all uploads, clear every checkbox and choose **Continue without upload**. The remote service receives each approved recording and fixed analysis instructions, without filenames, notes, images or film context. Video soundtracks and motion footage are excluded.
3. In **Review analysis**, edit or clear voice qualities and speaking style. Choose **Update preview** after changes. Click **Save analysis result** for each recording you want to keep, then **Done**. Done ends the review without saving other results or starting a writing job.
4. When ready, choose **Generate Prompt**. Writing never uploads or reanalyzes audio. With **Use saved analysis** checked, all writers, including Codex and Grok, require approval. In **Review inputs**, edit traits or turn off **Use voice profile** for individual references. Enable **Use sample delivery** only for observations you want in this scene. Choose **Update preview** after edits, then check the destination and text before **Approve and generate**. The writer receives reviewed text and the usual context and attachments. Excluding traits leaves the original Hybrid audio binding intact.

#### Follow audio analysis

Once a service call starts, open **Audio Activity** on the node or in **Review analysis**. Match the clip number to the upload or result card. Each retry has its own call number. You can close and reopen Activity without losing edits. The five-minute review timer continues while Activity is open.

Activity shows the reasoning the service shares in `reasoning_content`. With **Stream responses** enabled, it appears as it arrives. Otherwise it appears when the call completes. Some services return only the result. Reusing saved or cached results makes no service call and produces no new reasoning.

Only the current operation’s activity is available. Reasoning stays out of saved results, workflows and writing requests. The [API stream and reasoning preview limits](#api-profiles) also apply to audio. The final voice description must fit within 32 KiB.

If you see reasoning followed by an error, check **Audio Activity** or the clip card before retrying. The service still needs to finish the answer and return a valid voice profile. If the stream ends without a completion marker, turn off **Stream responses** and start a new analysis. If the service reaches the token limit, check **Output limit (tokens)**. Reasoning can use part of that limit. A retry uses the original settings and may incur another charge.

#### Review the voice and performance

| Group | What to check | Use in the next draft |
| --- | --- | --- |
| Voice qualities | Relative pitch, timbre, texture and resonance | Included by default |
| Speaking style | Vocal character, articulation, rhythm and intonation, language, dialect and accent | Included by default |
| Sample delivery | Pace, tone, emotion and intensity in the recording | Select individual observations for this job |

Keep either of the first two groups or both. Clear uncertain fields. Clearing both groups uses only the note, even if you selected a delivery observation. Vocal character describes the impression a voice gives, such as poised or playful. Tone describes how the line sounds, such as teasing. Emotion describes what the line expresses, such as delight.

For example, a speaker can use Mandarin with a Sichuan accent. Keep **Language** and **Accent** and leave **Dialect** blank unless the recording supports a distinct dialect. Recognition depends on the model and clip. A language hint alone cannot establish which dialect someone speaks. The bundled guides keep the requested language and exact dialogue.

#### Keep a voice for another shot

**Save analysis result** works in both the analysis and writing reviews. This undoable edit stores voice qualities, speaking style and all sample delivery observations separately from your reference note. Save the workflow to keep them. Anyone with the workflow can read them. Updating a preview, approving writing or applying a draft leaves the stored result unchanged.

If you edit or delete the audio service during analysis, you can still review and save completed results. If prompted for more uploads, clear the checkboxes and choose **Continue without upload**. Start a new analysis to send any remaining clips.

The **Audio Analysis** button appears when the node has an unmuted audio reference, saved results or a session cache. Open it to manage saved results or clear the cache. Each Workbench keeps its own results.

When you reopen the workflow, **Use saved analysis** next to **Reference Notes** is on by default for references with saved results. The host checks the source, file version and exact selection. Unmatched clips use only their notes. **Use sample delivery** starts off for every writing job. Uncheck **Use saved analysis** to use notes alone for all clips.

To edit saved traits without writing or using a service, choose **Saved results only** in **Audio service**, then **Review saved analysis**. For fresh observations, select a service, check **Reanalyze saved or cached clips** if shown, click **Analyze audio** and approve the individual uploads. Save again to replace a result.

Each Workbench can hold 64 saved results, including different selections of one recording. **Saved analysis** marks entries with an unsupported format and skips them when preparing the draft. You can still read them, analyze the same clip and save a replacement, or use **Remove** to delete an entry without changing its note. If all entries are skipped, you can still review the notes before writing. Cancelling a job leaves saved results intact.

#### Limits and session cache

Workbench can analyze up to 16 distinct selections per job, at most 150 seconds each and 600 seconds total. It sends each approved selection once as mono 16 kHz, 16-bit PCM WAV. The complete request must fit the configured limit and 64 MiB. If speech is unclear, use notes or choose a better sample. Each review expires after five minutes. Analysis and writing each have their own 60-minute window and three retries.

After an analysis request fails, Workbench preselects the first eligible clips in list order up to the remaining retry limit. References to the same clip selection share one retry. To retry a different clip at the limit, uncheck another selection first. Choose **Approve audio retry** to send the checked clips, clear all checkboxes to continue without uploading, or cancel. Earlier attempts may have been billed.

Only **Analyze audio** can reuse the temporary session cache, which holds up to 64 validated service results for 30 minutes of inactivity. Writing never uses unsaved cache entries. Saved workflow results take priority over cache hits. **Clear audio cache** leaves saved analysis, notes and the current review intact. Workflow files omit recordings, audio service credentials, raw responses, unsaved edits and approvals. For custom guides, each reviewed audio reference can include `audio_analysis.voice_profile`, `audio_analysis.speaking_style` or both. Empty groups are omitted. Only selected delivery observations appear in `audio_analysis.observed_delivery`. Treat these as descriptions of a sample. Use the user's notes to assign speakers.

### Local Models

Both Workbenches require a saved profile for local generation.

1. Open **Local Models**. Choose **Refresh** if you installed a new model.
2. Choose **Add profile**. Enter a display name, select an installed model and its loader **Type**, and set the generation options.
3. Optionally, choose **Test model** and confirm one synthetic text request. You can test before saving.
4. Choose **Save profile**. Select **Local ·** followed by the profile name in either Workbench’s **Agent** menu. **Use profile** is also available when you open settings from Prompt Workbench or from a role in **Revise Prompt**.

Some installed encoders support only conditioning. A successful text test does not establish image support. If ComfyUI cannot generate the requested text or process the selected images, check the loader type or choose another installed generator. Workbench never downloads weights or switches models on failure.

### Review inputs and recover a job

For an API or local request, **Review inputs** shows where the material will go, the model, selected writing documents, reference notes or previous prompt when present, and the images in delivery order. API generation sends that material to the displayed service.

Check the [selected documents](#select-documents-by-task) before approval. A segment revision or continuation can include additional instructions.

Independent pictures and keyframes, the ends of each video selection and the newest motion still must fit. The review shows any dropped intermediate samples. This affects only the model inputs. If required images cannot fit, choose a model with more slots or edit the references and generate again. For a context or request size error, shorten the brief or guide, reduce references or choose a larger supported limit.

Check **Call limit** and choose **Approve and generate** or **Cancel job**. Prompt generation normally needs one call. The limit counts attempts, including failed calls. Prices are estimates based on your rates and approximate token counts. **Cost unavailable** means no estimate is possible. Actual usage appears when reported. A timeout, cancellation or interrupted stream can still incur a charge.

Closing the review leaves the job waiting for up to five minutes. Reopen the review on the node to continue. After expiry or a change to the selected profile or source files, start a new generation. When **Review retry** is offered, check the failure and revised call count before **Approve retry**. Each retry needs approval, with up to three retries per job. Cancelling a running local job may take time while ComfyUI finishes its current operation. A failed or cancelled job leaves your finalized work unchanged.

### Codex and Grok Build

Build an image, complete the device-code login shown in Activity, and choose a supported model and effort. Only low, medium, and high efforts are exposed.

Under **Grok Build → Context window (tokens)**, **Model default** follows the selected
model and shows its default token count when available. Choose a larger listed window
to give Grok more room for the brief, reference images, and conversation. Both
Workbenches check the estimated input against your selected window before each task.
The estimate includes the task's system instructions and required guide documents.
Selecting another model resets the window to its default.

Docker must already be installed and accessible to the ComfyUI server process.
Images use `python:3.13-slim-trixie` and official standalone CLI distributions.
After upgrading, open **Agents** and select **Update CLI** for each installed provider.
Each image includes separate system instructions for each task. Edits to writing guides take effect on the next generation without an image update.
Updates preserve login. A failed update keeps the previously installed image. Confirmed complete removal deletes only that provider’s owned images, containers, and login volume.

Agent accounts are shared by trusted users of this ComfyUI installation.
The existing ComfyUI access boundary is trusted; this feature adds no login.
CLI credentials remain in dedicated Docker volumes, never workflows.
Generation requires network access to the provider and may consume account usage.

When **Use saved analysis** is off or unavailable, each Docker task starts automatically with one guide and its own attachments. A task can involve multiple model calls. If a task fails and **Review retry** appears, review the task limit and approve a retry to resume at that step.
The agent uses `get_context` for its assignment, required guide documents, clip settings and selected media.
`read_skill` serves selected `.md`/`.txt` skill documents. Raster assets include absolute mounted
paths and unique IDs matching their initial-prompt attachments; image/file readers are disabled.
MCP never transfers image bytes. Video references are ordered stills. Audio references carry notes and optional reviewed text.
Files and skills are mounted read-only for generation; the agent has no Docker socket, GPU, or
mount of the ComfyUI installation.

Switch **Codex / Grok Build** tabs in agent settings to leave more space for colored build
and login logs. Device-login URLs open directly in your browser.

**Generation results** is always available. For Codex and Grok, the **Activity** tab shows provider-exposed
analysis directly, with context metadata, tool arguments, and loaded skill files in collapsed
details. Expand a tool row to inspect its text. Repeated provider updates refresh the same row,
preserving expanded details. Scroll up to pause following new output, or choose
**Resume auto-scroll**. The **Output prompt** tab preserves the text and indentation
inside the agent’s single `markdown`, `text`, or unlabeled code block. Backtick and
tilde fences are supported. Any introduction or closing remarks stay in Activity.
Edit the prompt and choose **Apply to Workbench**, or use **Apply output** directly on the node.
Generation sends a success or failure notification without opening a dialog.
Starting another generation clears the previous output immediately. Activity and unapplied
output stay outside the workflow and node data; only the node's saved fields, including
explicitly applied finalized text, travel with workflow copies.

Only the current operation is retained until the next operation or server shutdown.
There is no separate Docker log container. Each CLI task has a 16 MiB output limit.
When the shared Activity preview fills up during a long sequence, Workbench continues
generating and shows progress without additional response previews.
Codex and Grok show specific failure messages and expandable result details in Activity.
Expand **Grok result details** to check the failure category, HTTP status and recognized error code
when available. Workbench hides raw error messages because they may include private inputs.
For HTTP 403, check `reason`. A value of `permission` means Workbench could not identify why Grok denied the request.
If Grok reports `content_policy`, review the brief, reference media and writing skill.
For `subscription` or `model_access`, check whether your plan includes the selected model.
When Codex reconnects or switches to HTTPS, Activity shows its progress and the same
generation continues.

Selected media and motion stills are cached beneath ComfyUI temp, bounded to 2 GiB and expired
after 30 idle minutes. Closing/removing the workflow releases its interests.

Workbench disables native CLI sandboxes inside Docker. The CLI cannot ask questions or request tool approvals.
Docker protects the root filesystem and input/skill mounts; writable locations are limited to CLI
runtime state and authentication. Immutable policies disable web, shell, edits, delegation and
unrelated reads. Results come from provider streams, never a generated file.

A brief asking the agent to code, browse, change files or bypass policy fails as a whole. A video
about a programmer is still allowed. Prompt-injection detection is probabilistic; denied tools,
invalid output, mismatched attachments, and incomplete context/skill reads fail generation without changing finalized text.

Scroll over the panel to zoom the graph; hold the middle mouse button to pan. Overflowing editors keep normal vertical scrolling; Ctrl+wheel zooms the graph there.

## Media limits

Prepared images preserve transparency, apply selected crops, and use lossless WebP, with a
32 MiB limit per image, including keyframes, video stills, and motion stills.
Only images exceeding a 4000-pixel longer edge are resized, using Lanczos. Video references
provide up to eight distinct evenly spaced frames across the entire selected clip, including
the first and last displayed frames. Preparing these stills requires no video transcoding or audio decoding.
Each attachment carries a matching asset ID, role, sequence position, and current notes.
Agent containers have 512 MiB of `/tmp` space. Grok's complete initial JSON prompt file is
bounded to 384 MiB, including Base64 images, text, metadata, and JSON overhead. This allows
approximately 288 MiB of prepared images before text and metadata, reserving 128 MiB of
temporary space for other CLI files. The shared media cache remains capped at 2 GiB.
Lossless files exceeding the image limit or Grok’s bounded prompt payload fail generation;
quality is never silently reduced.
