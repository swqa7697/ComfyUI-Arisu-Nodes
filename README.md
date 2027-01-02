<p align="center">
  <img src="assets/icon.svg" alt="" width="128" height="128" />
</p>

<h1 align="center">ComfyUI-Arisu-Nodes</h1>

<p align="center">
  <strong>A package of useful ComfyUI nodes optimizing user experience.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/ComfyUI-%E2%89%A5%200.30.0-1a1a1a" alt="ComfyUI" />
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License" />
  <img src="https://img.shields.io/badge/API-ComfyUI%20V3-8a63d2" alt="ComfyUI V3 API" />
  <a href="https://github.com/swqa7697/ComfyUI-Arisu-Nodes/actions/workflows/comfyui-lane.yml"><img src="https://github.com/swqa7697/ComfyUI-Arisu-Nodes/actions/workflows/comfyui-lane.yml/badge.svg" alt="ComfyUI lane" /></a>
</p>

## Installation

Requires **ComfyUI >= 0.30.0**, **Python >= 3.10**, Pillow, and PyAV in ComfyUI's environment.
Recommend to use with Nodes 2.0 option **disabled**.

### ComfyUI-Manager

Search for **ComfyUI-Arisu-Nodes** in **Manager → Install Custom Nodes**, install it, and restart ComfyUI.

### Manual

Clone the pack into your ComfyUI installation:

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/swqa7697/ComfyUI-Arisu-Nodes.git
```

Ensure Pillow and PyAV are available in ComfyUI's Python environment, then restart ComfyUI.
Find the nodes under **Add Node → Arisu Nodes**.

#### Configuration

The pack creates `user/__arisu_nodes/config.arisu.jsonc` on first startup.
Use this file for the pack's server settings. To add external media directories,
edit `roots` with existing absolute paths (`"D:/Photos"` on Windows), then restart ComfyUI:

```jsonc
{
  // Edit these directories manually, then restart ComfyUI.
  "roots": {
    "photos": "/data/photos",
    "references": "/mnt/library/references"
  },
  // Managed by the Agents settings UI; manual editing is not recommended.
  "workbench": {}
}
```

ComfyUI's `input` and `output` directories are available by default.
Clients can browse these roots and use **Assemble Video → Delete Files…** to delete selected videos wherever the ComfyUI process has filesystem permission.
JSONC supports comments; omit trailing commas.

#### Optional setup

- **Custom director and writing skills** live in separate directories under ComfyUI's user directory. The pack creates both on startup. Administrators can add a folder with `SKILL.md` and supporting text files for each skill.
  - Put film planning guides in `user/__arisu_nodes/skills/director/<skill-name>/`. Choose `custom:<skill-name>` under **Film Setup → Director Skill**.
  - Put single-clip writing guides in `user/__arisu_nodes/skills/writing/<skill-name>/`. Select them in Prompt Workbench or assign them to a film or segment in Director Workbench. Older `skills/<skill-name>/` writers remain available unless a writer of the same name exists in `skills/writing/`.

  To [select documents by task](web/docs/ArisuMiniMaxH3PromptWorkbench/en.md#select-documents-by-task), add an optional `workbench.json` beside either role's `SKILL.md`. Without this file, Workbench follows local `.md` and `.txt` references recursively.

  To make a writing skill eligible for automatic Director selection, add a `director.json` beside `SKILL.md`.
  Provide a short `purpose`, a description of its writing `characteristics`, and an `inputs` array listing supported roles from `first`, `last`, `image`, `video`, and `audio`. Use an empty array for text-only writing.

## Using the pack

To try a complete graph, open one of the [example workflows](example_workflows).

### Save node layer order

In **Settings → Arisu Nodes → Workflow**, enable **Save Node Layer Order** to remember which overlapping nodes appear in front. Enable **Restore Node Layer Order** to apply that order when opening a workflow.

### Write a MiniMax H3 prompt

Enter text in **Finalized prompt** on **Prompt Workbench**, or generate a draft. Prompt and Director Workbench share the same agent settings.

1. Open **Settings → Arisu Nodes → Prompt Workbench → Agents**. Under **API Profiles**, add a compatible Chat Completions endpoint and model. For reasoning models, [set the token budget and optional reasoning effort](web/docs/ArisuMiniMaxH3PromptWorkbench/en.md#api-profiles). For local generation, [save a profile for an installed text generator](web/docs/ArisuMiniMaxH3PromptWorkbench/en.md#local-models) under **Local Models**. For Codex or Grok, set up Docker with Linux container support on the host, build the agent image, sign in, and select a model.
2. In **Prompt Workbench**, choose your agent and writing skill. Enter your **Requirements**. Connect **Video Settings** and **Resource Studio** to supply clip settings and references. For a continuation, the agent uses the previous clip’s final frames and its saved prompt when available. Describe what happens next in **Requirements**.
3. Click **Generate prompt**. For API and local models, review the destination, images and call limit, then approve generation. Review the **Output Prompt** in **Generation results**, then select **Apply to Workbench** to use it.

In both Workbenches, identify the speaker in the reference or asset note and give the new line in your requirements. To capture voice qualities and speaking style, [set up **Audio Analysis**](web/docs/ArisuMiniMaxH3PromptWorkbench/en.md#audio-analysis). You can **Test** the saved profile with one second of synthetic silence before uploading a recording.

Choose **Analyze audio** on the node. Eligible clips start checked. Review the selection before choosing **Approve upload**. Open **Audio Activity** to see any reasoning the service shares. Choose **Save analysis result** for each result you want to keep. Save the workflow to keep each node’s service choice and saved results. This leaves speaker notes unchanged. Writing never uploads audio. It uses notes and, by default, matching saved results you can edit or exclude before writing. The sample’s pace, tone, emotion and intensity are opt-in for each writing job.

### Direct a multi-segment film

Connect **Director Workbench** to the `prompt`, `video_settings`, and `resources` inputs on **MiniMax H3 Hybrid to Video**. In **Film Setup**, enter the film requirements and choose a duration range for individual segments.

Choose an agent for **Director** and **Writer** in [Film Setup](web/docs/ArisuMiniMaxH3DirectorWorkbench/en.md#choose-an-agent-and-review-calls). The writer uses **Same as Director** by default. You can set reasoning effort separately, even with one model. Choose a **Director Skill** and let the director assign writing skills or choose one for the film.

Add reference material to the asset library and click **Plan the film**. The director plans the sequence, then an independent writer drafts each segment in order. For API and local models, approve the outline request, then review the proposed calls for individual segments. Review and apply the completed plan. Select a **Sequence** card to edit or render that segment, or render the remaining segments in order. Save the workflow to keep the plan and its render records.

Use [**Revise Prompts**](web/docs/ArisuMiniMaxH3DirectorWorkbench/en.md#revise-several-prompts) to change selected segments or the entire film with one request. Keep the existing direction or revise it alongside the prompts. Review continuity checks and follow suggestions for other segments before applying the combined draft in one edit.

### Save and assemble takes

Connect your video to **Save Video Segment**, enter a project name, and set `clip_name`. Each render saves a separate take so you can compare performances or edits.

In **Assemble Video**, select takes from the project, browse for existing videos, or choose **Import from Director** to use the film's current takes in sequence. Reorder the clips and preview their joins with sound. Choose **Check Export** to review the duration and frame count, then **Export** to save the film under `<project>/exports/`.

## Nodes

Click a node name for its full reference, also available through the node's right-click **Help** menu.

### Common

| Node                                                                          | Summary                                                     |
| ----------------------------------------------------------------------------- | ----------------------------------------------------------- |
| [Path Builder](web/docs/ArisuPathBuilder/en.md)                               | Build a filename prefix from separate text fields.          |
| [Extract Last Images](web/docs/ArisuExtractLastImages/en.md)                  | Keep the last N images from a batch.                        |
| [Preview & Save Image](web/docs/ArisuPreviewSaveImage/en.md)                  | Preview images and save them on demand.                     |
| [Preview & Save Image (Upscale)](web/docs/ArisuPreviewSaveImageUpscale/en.md) | Upscale previewed images when saving.                       |
| [Load Image (Browse)](web/docs/ArisuLoadImage/en.md)                          | Browse and crop images from configured directories.         |
| [Resize Image](web/docs/ArisuResizeImage/en.md)                               | Resize and preview images by cropping, padding, fitting, or stretching. |
| [Save Video Segment](web/docs/ArisuSaveVideoSegment/en.md)                    | Save each render as a separate take with lossless audio for editing. |
| [Assemble Video](web/docs/ArisuAssembleVideo/en.md)                           | Arrange takes, preview joins, and export the finished film. |

### MiniMax H3

| Node                                                                                        | Summary                                                                       |
| ------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| [MiniMax H3 Model Loader](web/docs/ArisuMiniMaxH3ModelLoader/en.md)                         | Load an H3 checkpoint or combine two compatible checkpoints in hybrid mode.    |
| [MiniMax H3 Director Workbench](web/docs/ArisuMiniMaxH3DirectorWorkbench/en.md)             | Plan and render a film as a sequence of individually editable H3 generations. |
| [MiniMax H3 Prompt Workbench](web/docs/ArisuMiniMaxH3PromptWorkbench/en.md)                 | Write prompts or review drafts from a local model, an API, Codex or Grok.     |
| [MiniMax H3 Resource Studio](web/docs/ArisuMiniMaxH3ResourceStudio/en.md)                   | Arrange, crop, and trim keyframes and image, video, or audio references.      |
| [MiniMax H3 Hybrid to Video](web/docs/ArisuMiniMaxH3HybridToVideo/en.md)                    | Prepare an H3 video from a prompt, keyframes, and reference media. |
| [MiniMax H3 Hybrid to Video (Advanced)](web/docs/ArisuMiniMaxH3HybridToVideoAdvanced/en.md) | Set up H3 video generation with a second pass at a higher resolution. |
| [MiniMax H3 Video Settings](web/docs/ArisuMiniMaxH3VideoSettings/en.md)                     | Set canvas size, aspect ratio, and duration in one bundle.                    |
| [MiniMax H3 Video Settings (Upscale)](web/docs/ArisuMiniMaxH3VideoSettingsUpscale/en.md)    | Include a target size for latent upscaling.                                   |
| [MiniMax H3 Unpack Video Settings](web/docs/ArisuMiniMaxH3UnpackVideoSettings/en.md)       | Extract individual settings, including frame count, from a Director or Video Settings bundle. |
| [MiniMax H3 Motion Context Clip Index](web/docs/ArisuMiniMaxH3MotionContextClipIndex/en.md) | Set one clip number to load the previous clip and save the current one. |
| [MiniMax H3 SelfLift Progressive Sampler](web/docs/ArisuMiniMaxH3SelfLiftProgressiveSampler/en.md) | Generate video and audio with progressive video upscaling. |

## Acknowledgments

The **MiniMax H3 SelfLift Progressive Sampler** is a port of the original H3 sampler from [facok/comfyui-SelfLift](https://github.com/facok/comfyui-SelfLift). We thank the upstream contributors for adapting SelfLift to MiniMax H3 audio-video sampling.

## License

[GPL-3.0-only](LICENSE).
