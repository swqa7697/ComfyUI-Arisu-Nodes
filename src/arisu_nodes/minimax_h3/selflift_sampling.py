"""Progressive-resolution Euler sampling for MiniMax H3.

The last low-resolution evaluation supplies both the video prediction for the
lift and the audio state for the same Euler interval. The suffix resumes at
target resolution with the original schedule and number of evaluations.
"""

from __future__ import annotations

import logging
import os
from copy import copy
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import comfy.k_diffusion.sampling
import comfy.model_management
import comfy.model_patcher
import comfy.model_sampling
import comfy.nested_tensor
import comfy.sample
import comfy.samplers
import comfy.utils
import latent_preview
import torch
from comfy.sd import VAE
from comfy_extras.nodes_custom_sampler import Guider_Basic

from . import selflift_tiling
from .selflift_diagnostics import StageTimer, debug_dump, log_memory
from .selflift_guides import (
    calibrate_motion_lift,
    encode_masked_prefix,
    low_spatial_size,
    masked_motion_prefix,
    match_dropped_tail,
    match_masked_lift,
    prepare_keyframes,
)
from .selflift_lift import LatentLifter, artifact_aware_consistency_lift, paired_lifts

_LOGGER = logging.getLogger(__name__)

Samples = Union[torch.Tensor, comfy.nested_tensor.NestedTensor]


def _streams(samples: Samples) -> Tuple[List[torch.Tensor], bool]:
    if samples.is_nested:
        return list(samples.unbind()), True
    return [samples], False


def _pack(streams: List[torch.Tensor], nested: bool) -> Samples:
    if nested:
        return comfy.nested_tensor.NestedTensor(streams)
    return streams[0]


def _validate_sampling(model_sampling: Any, sampler: comfy.samplers.KSAMPLER):
    if not isinstance(model_sampling, comfy.model_sampling.CONST):
        raise ValueError("SelfLift requires a rectified-flow model")  # noqa: TRY004 - preserve the upstream validation contract
    if not isinstance(sampler, comfy.samplers.KSAMPLER) or sampler.sampler_function is not comfy.k_diffusion.sampling.sample_euler:
        raise ValueError("SelfLift requires the standard Euler sampler")
    if sampler.extra_options.get("s_churn", 0.0) != 0.0:
        raise ValueError("SelfLift requires Euler with s_churn=0")


def _validate_schedule(sigmas: torch.Tensor, transition_step: int):
    if sigmas.ndim != 1 or not sigmas.is_floating_point():
        raise ValueError("SelfLift: sigmas must be a one-dimensional floating-point tensor")
    if not torch.isfinite(sigmas).all() or (sigmas < 0).any():
        raise ValueError("SelfLift: sigmas must be finite and nonnegative")
    if sigmas.numel() < 2:
        return
    if not isinstance(transition_step, int) or not 1 <= transition_step <= sigmas.numel() - 2:
        raise ValueError(f"SelfLift: transition_step {transition_step} out of range for {sigmas.numel() - 1} steps")
    if (sigmas[1:] > sigmas[:-1]).any():
        raise ValueError("SelfLift: sigmas must be non-increasing")
    if (sigmas[:-1] <= 0).any():
        raise ValueError("SelfLift: only the final sigma may be zero")
    if sigmas[transition_step] >= 1:
        raise ValueError("SelfLift: the high-resolution starting sigma must be less than 1")


def finishes_denoising(sigmas: Optional[torch.Tensor]) -> bool:
    """Only a schedule with both sampling stages and a zero endpoint produces a clean join."""
    return sigmas is not None and sigmas.ndim == 1 and sigmas.numel() >= 3 and sigmas[-1].item() == 0


def _noise_masks(mask: Optional[Samples], streams: List[torch.Tensor]) -> Tuple[Optional[Samples], Optional[torch.Tensor]]:
    """Prepare native denoise masks and the target video mask used by the spatial lift."""
    if not streams or streams[0].ndim not in (4, 5):
        raise ValueError("SelfLift: expected a 4D image or 5D video latent size template")
    for stream in streams:
        if stream.ndim == 0 or any(size == 0 for size in stream.shape) or stream.shape[0] != streams[0].shape[0]:
            raise ValueError("SelfLift: latent streams must be nonempty and have the same batch size")
    if mask is None:
        return None, None
    masks, nested = _streams(mask)
    if not masks or len(masks) > len(streams):
        raise ValueError("SelfLift: each noise_mask stream must have a corresponding latent stream")
    for item, stream in zip(masks, streams):
        if not 2 <= item.ndim <= stream.ndim or not item.numel() or not torch.isfinite(item).all():
            raise ValueError("SelfLift: noise_mask streams must be nonempty finite spatial or spatiotemporal tensors")
    masks = [item.float().clamp(0.0, 1.0) for item in masks]
    video = masks[0]
    shape = streams[0].shape
    # The single-mask socket also accepts image masks for a whole batch of videos.
    # Make its batch axis explicit before ComfyUI scales to each stage's spatial grid.
    if len(shape) == 5 and video.ndim in (3, 4) and video.shape[0] == shape[0] and (video.ndim == 3 or video.shape[1] == 1):
        video = video.reshape(shape[0], 1, 1, *video.shape[-2:])
        masks[0] = video
    channels = shape[1] if video.ndim == len(shape) and video.shape[1] != 1 else 1
    full_shape = (shape[0], channels, *shape[2:])
    full = video if video.shape == full_shape else comfy.utils.reshape_mask(video, full_shape)
    return _pack(masks, nested), full


def _resume_sampler(sampler: comfy.samplers.KSAMPLER, model: comfy.model_patcher.ModelPatcher, state: Samples) -> comfy.samplers.KSAMPLER:
    """Resume Euler at the lifted state while the native inpaint path receives the original clean latent and noise."""
    packed = comfy.utils.pack_latents(state.unbind())[0] if state.is_nested else state

    def resume(denoiser: Any, initial: torch.Tensor, sigmas: torch.Tensor, **options: Any) -> torch.Tensor:
        # ComfyUI has now selected the high model and its full-resolution latent shapes.
        # Only the solver's starting point changes. Model conditioning, inpaint injection
        # and fractional masks retain the same clean anchors across the two stages.
        initial = model.model.process_latent_in(packed.to(initial))
        return sampler.sampler_function(denoiser, initial, sigmas, **options)

    resumed = copy(sampler)
    resumed.sampler_function = resume
    return resumed


def _euler_step(state: torch.Tensor, denoised: torch.Tensor, sigma: torch.Tensor, sigma_next: torch.Tensor) -> torch.Tensor:
    step = ((sigma_next - sigma) / sigma).to(device=state.device, dtype=state.dtype)
    return state + (state - denoised.to(state)) * step


def progressive_sample(
    model: comfy.model_patcher.ModelPatcher,
    conditioning: Sequence[Sequence[Any]],
    vae: VAE,
    latent_image: Dict[str, Any],
    sampler: comfy.samplers.KSAMPLER,
    sigmas: torch.Tensor,
    seed: int,
    transition_step: int,
    lowres_scale: float,
    rho: float,
    w_min: float,
    w_max: float,
    latent_upsample: str,
    latent_lifter: Optional[LatentLifter] = None,
    highres_tiling: bool = False,
    model_hires: Optional[comfy.model_patcher.ModelPatcher] = None,
    context_latent: Optional[Dict[str, Any]] = None,
    trim_frames: int = 0,
) -> Dict[str, Any]:
    """Sample a low-resolution prefix, lift the endpoint, then resume at target size."""
    _validate_schedule(sigmas, transition_step)
    if sigmas.numel() < 2:
        return latent_image
    if not 0.25 <= lowres_scale <= 1.0:
        raise ValueError("SelfLift: lowres_scale must be between 0.25 and 1")
    if not 0.0 <= rho <= 1.0:
        raise ValueError("SelfLift: rho must be between 0 and 1")
    if not 0.0 <= w_min <= w_max <= 1.0:
        raise ValueError("SelfLift: weights must satisfy 0 <= w_min <= w_max <= 1")

    model_sampling = model.get_model_object("model_sampling")
    _validate_sampling(model_sampling, sampler)

    streams, nested = _streams(
        comfy.sample.fix_empty_latent_channels(
            model,
            latent_image["samples"],
            latent_image.get("downscale_ratio_spacial", None),
            latent_image.get("downscale_ratio_temporal", None),
        )
    )
    noise_mask, video_mask = _noise_masks(latent_image.get("noise_mask"), streams)
    hires_base = model_hires if model_hires is not None else model
    high_model = selflift_tiling.tiled_model(hires_base, [tuple(stream.shape) for stream in streams]) if highres_tiling else hires_base
    video = streams[0].ndim == 5
    if video:
        b, c, t, H, W = streams[0].shape
    else:
        b, c, H, W = streams[0].shape
        t = None
    h, w = low_spatial_size(H, W, lowres_scale)
    low_shape = (b, c, t, h, w) if video else (b, c, h, w)
    _LOGGER.info(
        "[SelfLift plan] low_latent=%s target_latent=%s spatial_lift=(%.4f, %.4f) "
        "low_nfe=%d high_nfe=%d sigma_prediction=%.8g sigma_resume=%.8g "
        "rho=%.4f weights=(%.4f, %.4f) direct_lift=%s pixel_anchor=%s mask=%s hires_model=%s",
        low_shape,
        tuple(streams[0].shape),
        H / h,
        W / w,
        transition_step,
        sigmas.numel() - 1 - transition_step,
        sigmas[transition_step - 1].item(),
        sigmas[transition_step].item(),
        rho,
        w_min,
        w_max,
        "skipped" if rho == 1.0 and w_min == 1.0 else "external" if latent_lifter is not None else latent_upsample,
        rho > 0.0 and w_max > 0.0,
        "none" if video_mask is None else tuple(video_mask.shape),
        "custom" if model_hires is not None else "same",
    )

    device = comfy.model_management.intermediate_device()
    source_video = streams[0].to(device)
    audio_streams = [s.to(device) for s in streams[1:]]

    prefix = tail = None
    match_join = context_latent is not None and finishes_denoising(sigmas)
    if video:
        low_video = torch.nn.functional.interpolate(source_video.float(), size=(t, h, w), mode="trilinear", align_corners=False).to(
            dtype=source_video.dtype
        )
        prefix = masked_motion_prefix(latent_image, trim_frames, lowres_scale, vae, match_join=match_join)
        if prefix is not None:
            low_prefix, tail = encode_masked_prefix(prefix, vae, context_latent, h, w)
            if (h, w) != (H, W):
                # Spatial interpolation of compressed features does not encode the same picture on a smaller H3 grid.
                low_video[:, :, : prefix.shape[2]] = low_prefix
            del low_prefix
    else:
        low_video = torch.nn.functional.interpolate(source_video.float(), size=(h, w), mode="bilinear", align_corners=False).to(
            dtype=source_video.dtype
        )
    low_latent = _pack([low_video] + audio_streams, nested)
    del low_video, streams
    noise_low = comfy.sample.prepare_noise(low_latent, seed, latent_image.get("batch_index", None))

    total_steps = sigmas.shape[-1] - 1
    callback = latent_preview.prepare_callback(model, total_steps)
    disable_pbar = not comfy.utils.PROGRESS_BAR_ENABLED
    if video:  # keyframe cond latents share the generation grid on MiniMax H3
        conditioning_low = prepare_keyframes(conditioning, vae, h, w, context_latent, trim_frames)
    else:
        conditioning_low = conditioning

    transition = {}
    low_evaluations = 0

    def callback_low(step: int, x0: Samples, x: Samples, total: int) -> None:
        nonlocal low_evaluations
        step = low_evaluations
        low_evaluations += 1
        if low_evaluations > transition_step:
            raise RuntimeError("SelfLift: too many low-resolution callbacks for the Euler schedule")
        if step == transition_step - 1:
            transition["state"] = x
            transition["x0"] = x0
        # Preview decoders expect the target grid.  Decode a temporary lifted
        # preview while keeping the sampler state at its true low resolution.
        preview_x0 = x0
        if video:
            preview_streams, preview_nested = _streams(x0)
            preview_video = torch.nn.functional.interpolate(
                preview_streams[0].float(), size=(t, H, W), mode="trilinear", align_corners=False
            ).to(preview_streams[0].dtype)
            preview_x0 = _pack([preview_video] + preview_streams[1:], preview_nested)
            del preview_video, preview_streams
        elif x0.ndim == 4:
            preview_x0 = torch.nn.functional.interpolate(x0.float(), size=(H, W), mode="bilinear", align_corners=False).to(x0.dtype)
        result = callback(step, preview_x0, preview_x0, total_steps)
        del preview_x0
        low_timer.mark(f"step {step + 1}/{transition_step}" + (" (includes setup)" if step == 0 else ""))
        return result

    # The final low-resolution model evaluation is the Eq. 3 prediction. Its Euler
    # update is discarded and rebuilt after the resolution transition, preserving NFE.
    resolution_scale = getattr(model.get_model_object("latent_format"), "spacial_downscale_ratio", 1)
    low_timer = StageTimer("low_resolution", model.load_device, (h, w), resolution_scale)
    log_memory("low_resolution start", model.load_device)
    low_guider = Guider_Basic(model)
    low_guider.set_conds(conditioning_low)
    low_guider.sample(
        noise_low,
        low_latent,
        sampler,
        sigmas[: transition_step + 1],
        denoise_mask=noise_mask,
        callback=callback_low,
        disable_pbar=disable_pbar,
        seed=seed,
    )
    if low_evaluations != transition_step:
        raise RuntimeError(
            f"SelfLift: expected {transition_step} low-resolution callbacks, received {low_evaluations}; check sampler wrappers"
        )
    low_timer.finish()
    log_memory("low_resolution end", model.load_device)
    transition_timer = StageTimer("transition", model.load_device, (H, W), resolution_scale)
    low_streams, nested = _streams(transition.pop("state"))
    x0_streams, _ = _streams(transition.pop("x0"))
    sigma_k = sigmas[transition_step - 1]
    sigma_next = sigmas[transition_step]
    auxiliary_next = [
        _euler_step(state.to(device), denoised.to(device), sigma_k, sigma_next) for state, denoised in zip(low_streams[1:], x0_streams[1:])
    ]
    latent_format = model.get_model_object("latent_format")
    z0_low_vae = latent_format.process_out(x0_streams[0].float()).to(device)
    audio_noise = _streams(noise_low)[0][1:] if noise_mask is not None else []
    del low_latent, noise_low, low_streams, x0_streams, conditioning_low, low_guider
    transition_timer.mark("prepare_endpoint")
    log_memory("transition endpoint_ready", model.load_device)

    # Artifact-Aware Consistency Lift (Eqs. 4-9); skip branches the weights discard
    need_pix = rho > 0.0 and w_max > 0.0
    need_lat = not (rho >= 1.0 and w_min >= 1.0 and w_max >= 1.0)
    z_lat_vae, z_pix_vae = paired_lifts(z0_low_vae, vae, (H, W), latent_upsample, latent_lifter, need_lat=need_lat, need_pix=need_pix)
    transition_timer.mark("paired_lifts")
    log_memory("transition lifts_ready", model.load_device)
    z_lat = z_lat_vae
    if prefix is not None and (h, w) != (H, W) and latent_lifter is not None and z_lat is not None:
        # Native inpainting held the same picture on the low grid. Measure the learned
        # lift on those rows before replacing them with the original high-resolution hold.
        z_lat = match_masked_lift(z_lat, prefix)
    if z_lat is not None:
        z_lat = latent_format.process_in(z_lat)
    z_pix = latent_format.process_in(z_pix_vae) if z_pix_vae is not None else None
    # Rank spatial locations across channels, then restore each channel's own protected values.
    lift_mask = video_mask.amax(dim=1, keepdim=True) if video_mask is not None else None
    z0_high = artifact_aware_consistency_lift(z_lat, z_pix, rho, w_min, w_max, mask=lift_mask)
    if video and trim_frames and video_mask is None and (h, w) != (H, W):
        z0_high = latent_format.process_in(calibrate_motion_lift(latent_format.process_out(z0_high), conditioning, trim_frames))
    if video_mask is not None:
        # restore the keep-region with the true original instead of any lifted estimate
        m_cast = video_mask.to(z0_high)
        z0_high = z0_high * m_cast + latent_format.process_in(source_video.to(z0_high)) * (1.0 - m_cast)
    if os.environ.get("SELFLIFT_DEBUG", "0") == "1":
        debug_dump(
            vae,
            {
                "z0_low": z0_low_vae,
                "z_lat": z_lat_vae,
                "z_pix": z_pix_vae,
                "z0_high": latent_format.process_out(z0_high),
            },
        )
    z0_high = z0_high.to(device)
    del z0_low_vae, z_lat_vae, z_pix_vae, z_lat, z_pix
    transition_timer.mark("correction_and_debug")
    log_memory("transition correction_ready", model.load_device)

    # Re-noise the corrected video/image endpoint at the sigma of the reused model
    # evaluation, then complete that Euler interval without another denoiser call.
    video_noise = comfy.sample.prepare_noise(z0_high, (seed + 1) % (1 << 64), latent_image.get("batch_index", None)).to(z0_high)
    video_state = model_sampling.noise_scaling(sigma_k, video_noise, z0_high)
    next_streams = [_euler_step(video_state, z0_high, sigma_k, sigma_next)] + auxiliary_next
    del z0_high, video_state, auxiliary_next
    if noise_mask is None:
        # With no inpaint anchors the standard zero-noise resume needs no extra copy of the lifted state.
        resume_streams = [model_sampling.inverse_noise_scaling(sigma_next, stream) for stream in next_streams]
        resume_latent = model.model.process_latent_out(_pack(resume_streams, nested))
        resume_noise = _pack([torch.zeros_like(stream) for stream in resume_streams], nested)
        resume_sampler = sampler
        del resume_streams
    else:
        resume_latent = _pack([source_video] + audio_streams, nested)
        resume_noise = _pack([video_noise] + audio_noise, nested)
        resume_sampler = _resume_sampler(sampler, high_model, model.model.process_latent_out(_pack(next_streams, nested)))
    del next_streams, video_noise
    transition_timer.mark("renoise")
    transition_timer.finish()
    log_memory("transition end / high_resolution start", model.load_device)

    high_evaluations = 0

    def callback_high(step: int, x0: Samples, x: Samples, total: int) -> None:
        nonlocal high_evaluations
        step = high_evaluations
        high_evaluations += 1
        if high_evaluations > total_steps - transition_step:
            raise RuntimeError("SelfLift: too many high-resolution callbacks for the Euler schedule")
        result = callback(step + transition_step, x0, x, total_steps)
        high_timer.mark(f"step {step + 1}/{total_steps - transition_step}" + (" (includes setup)" if step == 0 else ""))
        return result

    high_timer = StageTimer("high_resolution", model.load_device, (H, W), resolution_scale)
    if highres_tiling:
        _LOGGER.info("[SelfLift plan] automatic high-resolution tiling enabled; preparation selects the tile count")
    high_guider = Guider_Basic(high_model)
    high_guider.set_conds(conditioning)
    out = high_guider.sample(
        resume_noise,
        resume_latent,
        resume_sampler,
        sigmas[transition_step:],
        denoise_mask=noise_mask,
        callback=callback_high,
        disable_pbar=disable_pbar,
        seed=seed,
    )
    del resume_latent, resume_noise
    if high_evaluations != total_steps - transition_step:
        raise RuntimeError(
            f"SelfLift: expected {total_steps - transition_step} high-resolution callbacks, received {high_evaluations}; check sampler wrappers"
        )

    if match_join and tail is not None:
        final_streams, final_nested = _streams(out)
        final_streams[0] = match_dropped_tail(final_streams[0], tail, prefix.shape[2])
        out = _pack(final_streams, final_nested)
    result = latent_image.copy()
    result["samples"] = out.to(device=comfy.model_management.intermediate_device(), dtype=comfy.model_management.intermediate_dtype())
    high_timer.finish()
    log_memory("high_resolution end", model.load_device)
    return result
