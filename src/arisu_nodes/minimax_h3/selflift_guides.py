"""Prepare H3 keyframes and calibrate spatial lifts from motion overlaps."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

import torch
import torch.nn.functional as F
from comfy.ldm.minimax.vae import MiniMaxH3VideoVAE
from comfy.nested_tensor import NestedTensor
from comfy.sd import VAE

from .core import AUDIO_CHANNELS, AUDIO_LATENT_CHANNELS, MOTION_WINDOWS, VIDEO_LATENT_CHANNELS, video_frame_count, video_latent_t

Conditioning = Sequence[Sequence[Any]]
_LOGGER = logging.getLogger(__name__)
_MOTION_STEPS = {int(frames): video_latent_t(int(frames)) for frames in MOTION_WINDOWS}


def calibrate_motion_lift(lifted: torch.Tensor, conditioning: Conditioning, trim_frames: int) -> torch.Tensor:
    """Calibrate a lifted prediction against its known Motion Context overlap.

    Fit a regularized affine channel transform in VAE latent space, then apply
    the same transform to the new frames. Unlike a channel-mean offset, this
    also accounts for changes in contrast and relationships between channels.
    The fit uses only existing latents; it does not decode or encode the body.
    """
    if not trim_frames:
        return lifted
    reference = None
    for _, metadata in conditioning:
        keys = metadata.get("minimax_keyframes") or []
        rows = _head_rows(keys, trim_frames)
        if not rows:
            continue
        current = torch.cat([keys[i]["latent"] for i in rows], dim=2).detach().to(device="cpu", dtype=torch.float64)
        if reference is not None and not torch.equal(reference, current):
            _LOGGER.warning("SelfLift: different Motion Context anchors have no shared channel calibration; leaving the lift unchanged")
            return lifted
        reference = current
    if reference is None:
        return lifted
    steps = reference.shape[2]
    if (
        lifted.ndim != 5
        or lifted.shape[2] < steps
        or reference.shape[0] != 1
        or reference.shape[1:] != (lifted.shape[1], steps, *lifted.shape[-2:])
    ):
        raise ValueError("SelfLift: the Motion Context overlap does not match the lifted video")
    target = reference.movedim(1, -1).reshape(-1, lifted.shape[1])
    if not torch.isfinite(target).all():
        raise ValueError("SelfLift: Motion Context contains non-finite latent values")
    target_mean = target.mean(0)
    target_centered = target - target_mean
    if target_centered.square().mean() <= 1e-8:
        return lifted
    identity = torch.eye(lifted.shape[1], dtype=torch.float64)
    outputs = []
    for video in lifted.split(1):
        source = video[:, :, :steps].detach().to(device="cpu", dtype=torch.float64).movedim(1, -1).reshape_as(target)
        if not torch.isfinite(source).all():
            raise ValueError("SelfLift: the lifted overlap contains non-finite latent values")
        if torch.equal(source, target):
            outputs.append(video)
            continue
        source_mean = source.mean(0)
        centered = source - source_mean
        covariance = centered.T @ centered / len(source)
        if covariance.diag().mean() <= 1e-8:
            outputs.append(video)
            continue
        cross = centered.T @ target_centered / len(source)
        # Penalize deviation from identity, not from zero. Regularization keeps
        # rank-deficient overlaps solvable without fitting unconstrained axes.
        ridge = (0.01 * covariance.diag().mean()).clamp_min(1e-8)
        matrix = torch.linalg.solve(covariance + ridge * identity, cross + ridge * identity).float()
        bias = (target_mean - source_mean @ matrix.double()).float()
        corrected = video.float().movedim(1, -1) @ matrix.to(video.device) + bias.to(video.device)
        outputs.append(corrected.movedim(-1, 1).to(video.dtype))
    return torch.cat(outputs, dim=0)


def _blur_lift(frames: torch.Tensor) -> torch.Tensor:
    """Separate broad colors from texture without mixing adjacent video frames."""
    kernel = frames.new_tensor([1, 4, 6, 4, 1]).div_(16)
    horizontal = kernel.view(1, 1, 1, 5).expand(frames.shape[1], 1, 1, 5)
    broad = F.conv2d(F.pad(frames, (2, 2, 0, 0), mode="reflect"), horizontal, groups=frames.shape[1])
    return F.conv2d(F.pad(broad, (0, 0, 2, 2), mode="reflect"), horizontal.transpose(2, 3), groups=frames.shape[1])


def _center_picture(frames: torch.Tensor) -> torch.Tensor:
    return frames - frames.mean((-2, -1), keepdim=True)


def _channel_adjustment(features: torch.Tensor, matrix: torch.Tensor) -> torch.Tensor:
    return _center_picture((features.movedim(1, -1) @ matrix).movedim(-1, 1))


def _fit_channel_residual(
    source: torch.Tensor,
    residual: torch.Tensor,
    weights: torch.Tensor,
    scale: torch.Tensor,
    *,
    ridge: float,
    limit: float,
    strength: float = 1.0,
) -> Optional[torch.Tensor]:
    """Fit a bounded correction on registered samples; return a matrix in native latent units."""
    channels = source.shape[1]
    basis = weights / scale
    x = (source * basis).movedim(1, -1).reshape(-1, channels).double()
    error = (residual * basis).movedim(1, -1).reshape_as(x).double()
    gram = x.T @ x
    energy = gram.diag().mean()
    if energy <= 1e-8 * source.shape[-2] * source.shape[-1]:
        return None
    gram.diagonal().add_(ridge * energy)
    transfer = torch.linalg.solve(gram, x.T @ error)
    u, singular, vh = torch.linalg.svd(transfer, full_matrices=False)
    transfer = (u * (strength * singular).clamp_max(limit)) @ vh
    # A shuffled picture can have identical channel histograms. Fitting it
    # would suppress real contrast. Require the known colors to be predictable.
    if (x @ transfer - error).square().sum() >= 0.5 * (x + error).square().sum():
        return None
    units = scale.flatten()
    return (transfer.float() / units[:, None]) * units[None, :]


def _detail_transfer(
    source: torch.Tensor, target: torch.Tensor, broad: torch.Tensor, coarse: torch.Tensor, weights: torch.Tensor, valid: torch.Tensor
) -> Optional[torch.Tensor]:
    """Learn fine color relationships and protect the contrast of edges seen in the hold."""
    detail = source - broad
    desired = target - _blur_lift(target)
    corrected = source + _channel_adjustment(broad, coarse)
    current = corrected - _blur_lift(corrected)
    # Normalize each channel and give smooth areas and busy edges comparable influence.
    scale = (detail.square() * weights).sum(0).mean((-2, -1), keepdim=True).sqrt().unsqueeze(0)
    valid = valid & (scale > 1e-4)
    scale = scale.clamp_min(0.05)
    local_power = (detail / scale).square().mean(1, keepdim=True)
    local = F.avg_pool2d(F.pad(local_power, (2, 2, 2, 2), mode="reflect"), 5, stride=1).sqrt().clamp_(0.65, 2.5)
    fine = _fit_channel_residual(detail, desired - current, weights.sqrt() * valid / local, scale, ridge=0.15, limit=0.55)
    if fine is None:
        return None

    # A least-squares fit softens imperfectly reconstructed edges. Use the
    # measured target energy to restore a bounded fraction of the lost contrast.
    delta = _channel_adjustment(detail, fine)
    corrected = corrected + delta
    current = corrected - _blur_lift(corrected)
    basis = _center_picture(detail + delta)
    basis = basis - _blur_lift(basis)

    def average(values: torch.Tensor) -> torch.Tensor:
        return (values.double() * weights).sum(0).mean((-2, -1))

    difference = average(desired.square() - current.square())
    cross = average(current * basis)
    denominator = cross + (cross.square() + average(basis.square()) * difference).clamp_min(0).sqrt()
    gain = torch.where(denominator > 1e-6, difference / denominator.clamp_min(1e-6), 0)
    gain = (0.75 * gain).clamp(-0.18, 0.18).float() * valid.flatten()
    return fine * (1 + gain) + torch.diag(gain)


def _match_masked_features(video: torch.Tensor, prefix: torch.Tensor, reliable: torch.Tensor) -> None:
    """Calibrate each new frame from its own features before full-resolution refinement."""
    steps = len(prefix)
    if steps < 5 or steps == len(video) or min(prefix.shape[-2:]) < 3 or not reliable.any():
        return
    source = video[:steps].detach().to(device="cpu", dtype=torch.float32)
    target = prefix.detach().to(device="cpu", dtype=torch.float32)
    if torch.equal(source, target):
        return
    # Give the five phases of an H3 cycle equal weight even in a partial final cycle.
    phase = torch.arange(steps) % 5
    weights = phase.bincount()[phase].float().reciprocal()
    weights = (weights / weights.sum()).view(steps, 1, 1, 1)
    broad = _blur_lift(source)
    colors = _center_picture(broad)
    scale = (colors.square() * weights).sum(0).mean((-2, -1), keepdim=True).sqrt().unsqueeze(0)
    valid = reliable.reshape_as(scale) & (scale > 1e-4)
    # The subsequent high-resolution denoising partly attenuates the coarse correction.
    coarse = _fit_channel_residual(
        colors,
        _center_picture(_blur_lift(target)) - colors,
        weights.sqrt() * valid,
        scale.clamp_min(0.15),
        ridge=0.005,
        limit=1.25,
        strength=1.3,
    )
    if coarse is None:
        return
    fine = _detail_transfer(source, target, broad, coarse, weights, valid)
    coarse = coarse.to(video.device)
    if fine is not None:
        fine = fine.to(video.device)
    for body in video[steps:].split(5):
        frames = body.float()
        broad = _blur_lift(frames)
        change = _channel_adjustment(broad, coarse)
        if fine is not None:
            change += _channel_adjustment(frames - broad, fine)
        body.add_(change.to(body))


def match_masked_lift(lifted: torch.Tensor, prefix: torch.Tensor) -> torch.Tensor:
    """Recover channel levels and shared spatial appearance from the same held picture at both resolutions."""
    overlap = lifted[:, :, : prefix.shape[2]]
    axes = (2, 3, 4)
    source_std, source_mean = torch.std_mean(overlap.detach().to(device="cpu", dtype=torch.float64), dim=axes, unbiased=False, keepdim=True)
    target_std, target_mean = torch.std_mean(prefix.detach().to(device="cpu", dtype=torch.float64), dim=axes, unbiased=False, keepdim=True)
    if not all(torch.isfinite(stat).all() for stat in (source_std, source_mean, target_std, target_mean)):
        raise ValueError("SelfLift: the masked Motion Context overlap contains non-finite latent values")
    # A nearly flat or poorly reconstructed channel can still anchor its mean.
    # Do not extrapolate an overlap's gain beyond a factor of two into an unseen shot.
    ratio = target_std / source_std.clamp_min(1e-4)
    reliable = (source_std > 1e-4) & (target_std > 1e-4) & (ratio >= 0.5) & (ratio <= 2.0)
    gain = torch.where(reliable, ratio, 1.0)
    offset = target_mean - source_mean * gain
    matched = (lifted * gain.to(lifted)).add_(offset.to(lifted))
    for video, held, valid in zip(matched, prefix, reliable):
        _match_masked_features(video.transpose(0, 1), held.transpose(0, 1), valid)
    return matched


def match_dropped_tail(video: torch.Tensor, tail: torch.Tensor, held_steps: int) -> torch.Tensor:
    """Match the finished video's first free step to the same step in its predecessor."""
    axes = (2, 3, 4)
    reference = tail.detach().to(device="cpu", dtype=torch.float64).mean(axes, keepdim=True)
    current = video[:, :, held_steps : held_steps + 1].detach().to(device="cpu", dtype=torch.float64).mean(axes, keepdim=True)
    offset = reference - current
    spread = video[:, :, :held_steps].detach().to(device="cpu", dtype=torch.float64).std(axes, keepdim=True)
    if not torch.isfinite(offset).all() or not torch.isfinite(spread).all():
        raise ValueError("SelfLift: the Motion Context join contains non-finite latent values")
    # A large channel shift is a poor reference for the rest of the clip.
    if (offset.abs() > spread).any():
        _LOGGER.warning("SelfLift: keeping the sampled levels because a join offset exceeds the held channel spread")
        return video
    if not offset.any():
        return video
    _LOGGER.info("[SelfLift join] channel offset to the dropped tail: mean %.4f max %.4f", offset.abs().mean(), offset.abs().max())
    matched = video.clone()
    matched[:, :, held_steps:] += offset.to(video)
    return matched


def _resize_latent(latent: torch.Tensor, h: int, w: int) -> torch.Tensor:
    """Preserve the spatial-only fallback for guides with no accompanying pixels."""
    frames = latent.transpose(1, 2).flatten(0, 1) if latent.ndim == 5 else latent
    frames = frames.float()
    resized = F.interpolate(frames, size=(h, w), mode="bilinear", align_corners=False)
    resized = resized + (frames.mean(dim=(-2, -1), keepdim=True) - resized.mean(dim=(-2, -1), keepdim=True))
    if latent.ndim == 5:
        resized = resized.unflatten(0, (latent.shape[0], latent.shape[2])).transpose(1, 2)
    return resized.to(latent)


def _encode_pixels(pixels: torch.Tensor, vae: VAE, h: int, w: int, template: torch.Tensor, steps: int) -> torch.Tensor:
    """Resize a continuous F,H,W,C pixel sequence before its single VAE encode."""
    ratio = vae.spacial_compression_encode()
    low = F.interpolate(
        pixels[..., :3].movedim(-1, 1).float(), size=(h * ratio, w * ratio), mode="bilinear", align_corners=False, antialias=True
    )
    encoded = vae.encode(low.movedim(1, -1))
    if encoded.shape != (1, template.shape[1], steps, h, w):
        raise ValueError(f"SelfLift: the video VAE returned an unexpected low-resolution guide shape {tuple(encoded.shape)}")
    return encoded.to(template)


def _head_rows(keyframes: Sequence[Dict[str, Any]], trim: int) -> List[int]:
    """Locate the one-token rows belonging to the timed H3 video prefix."""
    if trim <= 0:
        return []
    steps = 1 if trim == 1 else video_latent_t(trim)
    if trim != 1 and video_frame_count(steps) != trim:
        return []
    timed = sorted(
        (kf["resolved_frame_index"], i)
        for i, kf in enumerate(keyframes)
        if kf.get("latent") is not None and 0 <= kf.get("resolved_frame_index", -1) < trim
    )
    # Each cycle represents 17 frames in five tokens spanning 1, 4, 4, 4, 4 frames.
    if len(timed) != steps or any(frame != 17 * (k // 5) + (0, 1, 5, 9, 13)[k % 5] for k, (frame, _) in enumerate(timed)):
        return []
    rows = [i for _, i in timed]
    shape = keyframes[rows[0]]["latent"].shape
    if len(shape) != 5 or shape[0] != 1 or shape[2] != 1 or any(keyframes[i]["latent"].shape != shape for i in rows):
        return []
    return rows


def has_pinned_head(conditioning: Conditioning, trim_frames: int) -> bool:
    """Only a matching keyframe run can use the optional previous video for decoder warmup."""
    return any(_head_rows(metadata.get("minimax_keyframes") or [], trim_frames) for _, metadata in conditioning)


def low_spatial_size(height: int, width: int, scale: float) -> Tuple[int, int]:
    """Round the low-resolution H3 latent to its spatial patch grid."""
    return max(2, round(height * scale / 2) * 2), max(2, round(width * scale / 2) * 2)


def masked_motion_prefix(latent: Dict[str, Any], trim: int, scale: float, vae: VAE, *, match_join: bool = False) -> Optional[torch.Tensor]:
    """Find a full-frame H3 hold; without explicit timing require a matching joint AV mask."""
    samples, masks = latent.get("samples"), latent.get("noise_mask")
    if not isinstance(samples, NestedTensor) or not isinstance(masks, NestedTensor):
        return None
    streams, denoise_masks = samples.unbind(), masks.unbind()
    if len(streams) != 2 or len(denoise_masks) != 2:
        return None
    video, audio = streams
    mask, audio_mask = denoise_masks
    if video.ndim != 5 or video.shape[0] != 1 or not all(video.shape) or mask.shape != video.shape:
        return None
    if not match_join and low_spatial_size(*video.shape[-2:], scale) == video.shape[-2:]:
        return None
    model = getattr(vae, "first_stage_model", None)
    if isinstance(model, MiniMaxH3VideoVAE) and (not hasattr(model, "encoder") or not hasattr(model, "decoder")):
        return None
    if trim:
        steps = _MOTION_STEPS.get(trim, 0)
    else:
        if (
            video.shape[1] != VIDEO_LATENT_CHANNELS
            or video.shape[2] % 5 != 2
            or audio.shape[:3] != (1, AUDIO_LATENT_CHANNELS, AUDIO_CHANNELS)
            or audio.ndim != 4
            or audio.shape != audio_mask.shape
            or audio.shape[-1] < 2
        ):
            return None
        steps = int((mask[0, 0, :, 0, 0] == 0).sum().item())
        if steps not in _MOTION_STEPS.values():
            return None
        # Joint holds carry a channel-independent clean audio prefix and release it into generated sound.
        timeline = audio_mask[0, 0, 0]
        if not ((timeline[0] == 0) & (timeline[-1] == 1) & (timeline[1:] >= timeline[:-1]).all()) or not torch.equal(
            audio_mask, timeline.expand_as(audio_mask)
        ):
            return None
    if not 0 < steps < video.shape[2]:
        return None
    expected = torch.ones_like(mask[:1, :1, :, :1, :1])
    expected[:, :, :steps] = 0
    return video[:, :, :steps] if torch.equal(mask, expected.expand_as(mask)) else None


def _previous_video(context_latent: Dict[str, Any]) -> torch.Tensor:
    samples = context_latent.get("samples")
    if isinstance(samples, NestedTensor):
        samples = samples.unbind()
    if isinstance(samples, (list, tuple)) and samples:
        samples = samples[0]
    if not isinstance(samples, torch.Tensor) or samples.ndim not in (4, 5):
        raise ValueError("SelfLift: connect the previous Motion Context video latent to context_latent")
    return samples.unsqueeze(0) if samples.ndim == 4 else samples[:1]


def _history_window(history: torch.Tensor, pinned: torch.Tensor, masked: bool) -> Optional[int]:
    """Find the latest cycle-aligned copy of these exact guide tokens."""
    last = history.shape[2] - pinned.shape[2]
    if last < 0 or history.shape[:2] != pinned.shape[:2] or history.shape[-2:] != pinned.shape[-2:]:
        return None
    pinned = pinned.to(device=history.device)
    if masked:
        # Geiru drops one cycle or none. Only use decoder context from a uniquely matching tail.
        matches = [
            start
            for start in (last - 5, last)
            if start >= 0 and start % 5 == 0 and torch.equal(history.narrow(2, start, pinned.shape[2]).to(pinned.dtype), pinned)
        ]
        return matches[0] if len(matches) == 1 else None
    # Compare one scalar per candidate first. Avoid copying the full video or synchronizing the GPU for every token.
    candidates = (history[0, 0, : last + 1 : 5, 0, 0] == pinned[0, 0, 0, 0, 0]).nonzero().flatten().tolist()
    for index in reversed(candidates):
        start = index * 5
        if torch.equal(history.narrow(2, start, pinned.shape[2]), pinned):
            return start
    return None


def _motion_window(
    video: torch.Tensor, vae: VAE, context_latent: Optional[Dict[str, Any]], *, masked: bool = False
) -> Tuple[torch.Tensor, int, Optional[torch.Tensor]]:
    """Resolve the decoder window and any Geiru-dropped step from the same exact overlap."""
    if context_latent is None:
        return video, 0, None
    history = _previous_video(context_latent)
    start = _history_window(history, video, masked)
    if start is None:
        return video, 0, None
    end = start + video.shape[2]
    tail = history[:, :, end : end + 1] if masked and end + 5 == history.shape[2] else None
    model = getattr(vae, "first_stage_model", None)
    stock = (
        type(model) is MiniMaxH3VideoVAE
        and getattr(model, "noncausal", None) is False
        and getattr(model, "tokens_chunk_size", None) == 5
        and getattr(model, "token_drop", None) == 3
    )
    first = max(0, start - 5) if stock else 0
    if masked:
        # The stock decoder blends the following chunk into the end of the held window.
        # Whole-clip decoders can see beyond that chunk when producing the same frames.
        end = min(history.shape[2], end + 5) if stock else history.shape[2]
    return history[:, :, first:end], (start - first) // 5 * 17, tail


def _motion_pixels(video: torch.Tensor, vae: VAE, first_frame: int, trim: int) -> torch.Tensor:
    expected = 1 if video.shape[2] == 1 else video_frame_count(video.shape[2])
    pixels = vae.decode(video)
    if pixels.ndim == 5 and pixels.shape[0] == 1:
        pixels = pixels[0]
    if pixels.ndim != 4 or pixels.shape[0] != expected or pixels.shape[-1] != 3:
        raise ValueError("SelfLift: the video VAE did not decode the expected Motion Context frames")
    return pixels[first_frame : first_frame + trim]


def encode_masked_prefix(
    prefix: torch.Tensor, vae: VAE, context_latent: Optional[Dict[str, Any]], h: int, w: int
) -> Tuple[torch.Tensor, Optional[torch.Tensor]]:
    """Prepare the hold on the low grid and identify the first step discarded by Geiru."""
    window, first_frame, tail = _motion_window(prefix, vae, context_latent, masked=True)
    if prefix.shape[-2:] == (h, w):
        return prefix, tail
    pixels = _motion_pixels(window, vae, first_frame, video_frame_count(prefix.shape[2]))
    return _encode_pixels(pixels, vae, h, w, prefix, prefix.shape[2]), tail


def prepare_keyframes(
    conditioning: Conditioning,
    vae: VAE,
    h: int,
    w: int,
    context_latent: Optional[Dict[str, Any]],
    trim_frames: int,
) -> Conditioning:
    """Encode available source pixels on the low grid and preserve other conditioning fields."""
    motion_cache: Dict[Tuple[int, ...], Tuple[torch.Tensor, ...]] = {}
    still_cache: Dict[Tuple[int, int], torch.Tensor] = {}

    result = []
    for embedding, metadata in conditioning:
        keys = metadata.get("minimax_keyframes") or []
        rows = _head_rows(keys, trim_frames)
        replacements = {}
        if rows:
            parts = [keys[i]["latent"] for i in rows]
            signature = tuple(id(p) for p in parts)
            if any(p.shape[-2:] != (h, w) for p in parts):
                if signature not in motion_cache:
                    window, first_frame, _ = _motion_window(torch.cat(parts, dim=2), vae, context_latent)
                    pixels = _motion_pixels(window, vae, first_frame, trim_frames)
                    encoded = _encode_pixels(pixels, vae, h, w, parts[0], len(rows))
                    motion_cache[signature] = encoded.split(1, dim=2)
                replacements = dict(zip(rows, motion_cache[signature], strict=True))

        pixels_by_id = {id(latent): image for latent, image in metadata.get("arisu_keyframe_pixels", [])}
        low_keys = []
        for i, key in enumerate(keys):
            latent = key.get("latent")
            if latent is None or latent.shape[-2:] == (h, w):
                low_keys.append(key)
                continue
            if i in replacements:
                low_latent = replacements[i]
            elif id(latent) in pixels_by_id:
                image = pixels_by_id[id(latent)]
                identity = (id(latent), id(image))
                if identity not in still_cache:
                    still_cache[identity] = _encode_pixels(image, vae, h, w, latent, 1)
                low_latent = still_cache[identity]
            else:
                low_latent = _resize_latent(latent, h, w)
            low_keys.append({**key, "latent": low_latent})
        result.append((embedding, {**metadata, "minimax_keyframes": low_keys} if keys else metadata))
    return result
