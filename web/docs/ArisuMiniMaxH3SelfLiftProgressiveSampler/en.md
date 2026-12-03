# MiniMax H3 SelfLift Progressive Sampler

Run the first Euler steps on a smaller video latent, then finish at the target resolution. The transition reuses the last low-resolution prediction, so an eight-step schedule still uses eight denoiser evaluations. The audio stream keeps its original dimensions throughout.

## Wiring

1. Connect your H3 model to `model`. To use a different model for the full-resolution stage, connect it to `model_hires`. Both models must use the same architecture and latent format.
2. Set **MiniMax H3 Hybrid to Video** to the final canvas size. Use the conditioning that would feed a **Basic Guider** as SelfLift's `conditioning` input, and connect the H3 video VAE to `vae`. Both stages use this conditioning at CFG 1.0. When using Motion Context, its output supplies this conditioning.
3. Connect the prepared target latent to the sampler's `latent` input. Use Hybrid's output for standalone generation or Motion Context's `latent` output when using its hold settings.
4. Connect the standard `euler` sampler from **KSamplerSelect** to `sampler` and the model's sigma schedule to `sigmas`. Euler must have `s_churn=0`. Choose a lift mode below and send the output `latent` to the usual H3 video and audio decode path.

## Lift modes

| Mode | Settings | Behavior |
| --- | --- | --- |
| Learned latent lift | Select an H3 upscaler and set `rho=0` (default). | ComfyUI's native H3 model runs the checkpoint directly on the predicted video latent. The resolution transition skips the pixel anchor. |
| SelfLift-zero | Select `none` and set `rho>0`. Upstream suggests starting with `rho=0.6` and `w_min=w_max=1` for H3. | Compares the nearest-neighbor lift with a VAE decode, resize, and re-encode. Corrects the fraction of locations with the largest disagreement. |
| Hybrid (experimental) | Select an H3 upscaler and set `rho>0` and `w_max>0`. | Applies the same selective correction to the learned lift. |

Place optional H3 upscaler weights under `models/latent_upscale_models/`. Learned and hybrid lifts require a ComfyUI build with native MiniMax H3 latent upscaling. Existing H3 checkpoints, including `h3_upscaler_lms_v0.1.safetensors`, stay in the same selector. It defaults to the first installed filename containing `h3`, ignoring case. [Upstream H3 upscaler weights](https://huggingface.co/LBH-123-AI/Minimax_h3_latent_Upscaler)

## Controls

| Input | Default | Behavior |
| --- | --- | --- |
| `seed` | 0 | Seed for the low-resolution noise. The video transition uses the next seed, wrapping at 64 bits. |
| `control after generate` | Randomize | Choose how ComfyUI updates the seed for the next run. |
| `lowres_scale` | 0.5 | Scales latent height and width. The low-resolution grid rounds each dimension to an even size. |
| `transition_step` | 6 | Number of low-resolution steps. Leave at least one high-resolution step. The sigma at the start of that step must be below 1. |
| `rho` | 0.0 | Fraction of spatiotemporal locations selected for correction, per batch item. |
| `w_min`, `w_max` | 0.5, 1.0 | Smallest and largest correction weights at selected locations. Use `0 ≤ w_min ≤ w_max ≤ 1`. |
| `upscaler_model` | First installed H3 checkpoint, otherwise `none` | Select the checkpoint for a learned or hybrid lift. Select `none` for SelfLift-zero. |
| `upscaler_unload` | On | Releases the learned upscaler from VRAM after the lift, before the full-resolution stage. |
| `highres_tiling` | Off | **Experimental.** Selects 1–8 spatial tiles according to available memory. One tile uses the full frame. With multiple tiles, the final picture and sound can change even with the same seed. Each tile sees the full audio timeline and all references, but only part of the picture. The sampler blends video overlaps and weights each tile's audio prediction by its share of the picture. With Motion Context, this can affect the soundtrack you keep after trimming the pinned frames. Multi-tile sampling does not support ControlNet. |

An initialized latent can carry one spatial mask or separate video and audio masks. A value of 1 generates content, 0 preserves the input, and intermediate values allow a gradual handover. Both sampling stages use ComfyUI's denoise masks. The low-resolution stage scales the video mask to its spatial grid. The audio mask stays on the original audio timeline through the lift.

### Continuing a clip with H3 Motion Context

1. Feed Hybrid's conditioning and target latent to **Motion Context**. Connect **Load Latent** to its `context_latent`. In v0.8, wire Motion Context's `conditioning` and `latent` outputs directly to SelfLift. This works for both `masked` and `pinned`.
2. Decode the same final latent that you save for the next clip. Connect Motion Context's `trim_frames` and `geiru_drop` outputs to **Motion Context Trim** so picture and sound share the same cut. Geiru drop removes the last 17 frames of every sampled clip. Allow for this tail when timing dialogue or an ending action.
3. For either hold, connect Motion Context's `trim_frames` and Load Latent's `context_latent` to SelfLift to decode the overlap with its original temporal context. Older pinned workflows that connect Hybrid's latent directly to SelfLift still work. Use Join Match with the pinned, untrimmed tail it was designed to compare. The v0.8 examples bypass Join Match for masked hold.

With a **masked** hold, SelfLift decodes the carried picture, resizes it and encodes it when the early sampling steps use a smaller grid. This keeps fine lines in the first newly generated frames. The high-resolution stage uses the original held latent. The audio stays on its original grid through both stages.

At low resolution, SelfLift resizes Arisu Hybrid's fitted first/last images before VAE encoding. When the conditioning contains a recognizable sequence of pinned frames, SelfLift encodes those frames together. If the supplied history contains that sequence, preceding frames warm up the decoder. Otherwise the guide tokens themselves supply the pixels. Other keyframes keep their usual spatial resize. High-resolution steps use the original conditioning.

With a **masked** hold and a learned upscaler, SelfLift compares the upscaled overlap with the same frames from the original latent. It matches each channel’s level and contrast. For a hold of 22 frames or longer, it also measures how channels combine to reproduce broad colors and fine details across the shared picture. The measured edge contrast limits how much texture changes. When the shared picture predicts these features reliably, SelfLift applies the correction to each new frame before full-resolution refinement. This helps hair keep its color and highlights as it moves. Short or poorly matched overlaps use the channel-level correction alone. A flat channel supplies only a level correction. SelfLift restores the original held frames and can recognize a joint video and audio hold without the optional inputs.

With a **pinned** hold, SelfLift takes its color reference from the timed keyframes in the conditioning. Both corrections use existing video latents. They add no VAE pass or denoiser evaluation and apply only when the spatial resolution changes. The audio continues on its original Euler schedule.

With a **masked** hold and **Geiru drop**, connect the previous clip’s full latent to `context_latent` to match brightness and color at the join. When sampling reaches zero sigma, SelfLift finds the held frames in that clip and compares the first dropped latent step with the first newly generated step. If the channel levels are close enough, it shifts the generated video by the measured difference. This works at any spatial scale and uses only the saved and sampled latents, with zero additional VAE encodes or decodes. The held frames and audio keep their sampled values.

If you use Motion Context's optional single-step refine pass, keep SelfLift on the main sampling branch and use the ordinary sampler for refinement.

## Diagnostics

The console reports the sampling plan and stage timings. Set `SELFLIFT_TIMING_SYNC=1` before starting ComfyUI for CUDA-synchronized timings, or `SELFLIFT_MEMORY_LOG=1` for memory snapshots. Set `SELFLIFT_DEBUG=1` to decode the first frame of each transition intermediate to PNG. The console reports the new `arisu-selflift-*` directory under ComfyUI's temp directory for each run.

The progressive sampler is adapted from **comfyui-SelfLift**, revision `835c3cf`. The SelfLift paper evaluated image models. The native ComfyUI learned lift runs the H3 upscaler architecture originally published by LBH-123-AI. [Sampler source](https://github.com/facok/comfyui-SelfLift/tree/835c3cf7919410f71f414688f049c6ca497789d0) · [SelfLift paper](https://arxiv.org/abs/2609.02036) · [H3 upscaler project](https://github.com/LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler)
