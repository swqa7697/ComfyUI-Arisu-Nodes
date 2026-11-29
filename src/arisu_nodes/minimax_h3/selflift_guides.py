"""Prepare H3 keyframes and calibrate spatial lifts from motion overlaps."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

import torch
import torch.nn.functional as F
from comfy.ldm.minimax.vae import MiniMaxH3VideoVAE
from comfy.nested_tensor import NestedTensor
from comfy.sd import VAE

from .core import video_frame_count, video_latent_t

Conditioning = Sequence[Sequence[Any]]
_LOGGER = logging.getLogger(__name__)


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


def _previous_video(context_latent: Dict[str, Any]) -> torch.Tensor:
    samples = context_latent.get("samples")
    if isinstance(samples, NestedTensor):
        samples = samples.unbind()
    if isinstance(samples, (list, tuple)) and samples:
        samples = samples[0]
    if not isinstance(samples, torch.Tensor) or samples.ndim not in (4, 5):
        raise ValueError("SelfLift: connect the previous Motion Context video latent to context_latent")
    return samples.unsqueeze(0) if samples.ndim == 4 else samples[:1]


def _history_window(history: torch.Tensor, pinned: torch.Tensor) -> Optional[int]:
    """Find the latest cycle-aligned copy of these exact guide tokens."""
    last = history.shape[2] - pinned.shape[2]
    if last < 0 or history.shape[:2] != pinned.shape[:2] or history.shape[-2:] != pinned.shape[-2:]:
        return None
    pinned = pinned.to(device=history.device)
    # Compare one scalar per candidate first. Avoid copying the full video or synchronizing the GPU for every token.
    candidates = (history[0, 0, : last + 1 : 5, 0, 0] == pinned[0, 0, 0, 0, 0]).nonzero().flatten().tolist()
    for index in reversed(candidates):
        start = index * 5
        if torch.equal(history.narrow(2, start, pinned.shape[2]), pinned):
            return start
    return None


def _motion_pixels(parts: Sequence[torch.Tensor], vae: VAE, context_latent: Optional[Dict[str, Any]], trim: int) -> torch.Tensor:
    video = torch.cat(parts, dim=2)
    if context_latent is not None:
        history = _previous_video(context_latent)
        start = _history_window(history, video)
        if start is not None:
            # A matching history provides decoder warmup. End it at the guide window even when the source has later frames.
            end = start + len(parts)
            model = getattr(vae, "first_stage_model", None)
            stock = (
                type(model) is MiniMaxH3VideoVAE
                and getattr(model, "noncausal", None) is False
                and getattr(model, "tokens_chunk_size", None) == 5
                and getattr(model, "token_drop", None) == 3
            )
            video = history[:, :, max(0, start - 5) if stock else 0 : end]
    expected = 1 if video.shape[2] == 1 else video_frame_count(video.shape[2])
    pixels = vae.decode(video)
    if pixels.ndim == 5 and pixels.shape[0] == 1:
        pixels = pixels[0]
    if pixels.ndim != 4 or pixels.shape[0] != expected or pixels.shape[-1] != 3:
        raise ValueError("SelfLift: the video VAE did not decode the expected Motion Context frames")
    return pixels[-trim:]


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
                    pixels = _motion_pixels(parts, vae, context_latent, trim_frames)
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
