"""Experimental spatial tiling of H3 high-resolution model evaluations.

Ported from facok/comfyui-SelfLift at 835c3cf.
"""

from __future__ import annotations

import inspect
import logging
import math
from functools import partial
from typing import Any, Dict, List, Optional, Sequence, Tuple

import comfy.ldm.common_dit
import comfy.model_base
import comfy.model_management
import comfy.patcher_extension
import comfy.sampler_helpers
import torch
from comfy.ldm.minimax.model import PackedLayout
from comfy.model_patcher import ModelPatcher
from comfy.patcher_extension import WrapperExecutor

from .core import selflift_tile_regions

_LOGGER = logging.getLogger(__name__)


def _packed_layout(signature: Tuple[int, int, int, int, int], payload: Dict[str, Any]) -> PackedLayout:
    options = {"keyframes": payload.get("keyframes"), "refs": payload.get("refs")}
    if "frame_count" in inspect.signature(PackedLayout).parameters:
        options["frame_count"] = payload.get("frame_count")
    return PackedLayout(*signature, **options)


def _tile_payload(
    payload: Dict[str, Any],
    context: torch.Tensor,
    video: torch.Tensor,
    audio: torch.Tensor,
    axis: int,
    start: int,
    end: int,
) -> Dict[str, Any]:
    height, width = video.shape[-2:]
    padded_height, padded_width = (height + 1) // 2 * 2, (width + 1) // 2 * 2
    full_layout = payload.get("layout")
    signature = (context.shape[1], video.shape[2], padded_height, padded_width, audio.shape[-1])
    if full_layout is None or full_layout.signature != signature:
        full_layout = _packed_layout(signature, payload)
    tiled = payload.copy()
    if payload.get("keyframes"):
        keyframes = []
        for keyframe in payload["keyframes"]:
            latent = keyframe.get("latent")
            if latent is None:
                keyframes.append(keyframe)
                continue
            if latent.shape[-2:] != (height, width):
                raise ValueError("SelfLift: tiled H3 keyframes must match the target latent height and width")
            region = latent.narrow(axis, start, end - start)
            keyframes.append({**keyframe, "latent": comfy.ldm.common_dit.pad_to_patch_size(region, (1, 2, 2)).contiguous()})
        tiled["keyframes"] = keyframes
        # H3 packs visual rows from keyframes first, then full reference images/videos.
        # The separate cond_audio_latents list already contains the full timeline windows.
        tiled["cond_video_latents"] = [kf["latent"] for kf in keyframes if kf.get("latent") is not None]
        tiled["cond_video_latents"].extend(ref["latent"] for ref in payload.get("refs") or [] if ref.get("latent") is not None)
    tile_height = end - start if axis == 3 else height
    tile_width = end - start if axis == 4 else width
    layout = _packed_layout(
        (context.shape[1], video.shape[2], (tile_height + 1) // 2 * 2, (tile_width + 1) // 2 * 2, audio.shape[-1]), tiled
    )
    for (source_start, source_end, kind), (target_start, target_end, _) in zip(full_layout.segments, layout.segments):
        positions = full_layout.position_ids[source_start:source_end]
        if kind in ("cond", "video"):
            positions = positions.reshape(-1, padded_height // 2, padded_width // 2, 3)
            positions = positions.narrow(axis - 2, start // 2, (end - start + 1) // 2).reshape(-1, 3)
        layout.position_ids[target_start:target_end].copy_(positions)
    tiled["layout"] = layout
    return tiled


def _tile_windows(regions: Sequence[Tuple[int, int]], length: int) -> List[torch.Tensor]:
    """Give each spatial cell a total blend weight of one across its overlapping tiles."""
    coverage = torch.zeros(length, dtype=torch.float32, device="cpu")
    windows = []
    for index, (start, end) in enumerate(regions):
        window = torch.ones(end - start, dtype=torch.float32, device="cpu")
        if index > 0:
            overlap = min(end, regions[index - 1][1]) - start
            window[:overlap] *= (torch.arange(overlap, dtype=torch.float32, device="cpu") + 0.5) / overlap
        if index + 1 < len(regions):
            overlap = end - regions[index + 1][0]
            window[-overlap:] *= 1.0 - (torch.arange(overlap, dtype=torch.float32, device="cpu") + 0.5) / overlap
        coverage[start:end].add_(window)
        windows.append(window)
    for (start, end), window in zip(regions, windows):
        window.div_(coverage[start:end])
    return windows


def _tiled_forward(
    executor: WrapperExecutor,
    streams: Sequence[torch.Tensor],
    timestep: torch.Tensor,
    context: torch.Tensor,
    transformer_options: Dict[str, Any],
    minimax_payload: Optional[Dict[str, Any]] = None,
    n_tiles: int = 2,
    plan: Optional[Dict[str, int]] = None,
    **kwargs: Any,
) -> List[torch.Tensor]:
    video, audio = streams
    axis = 3 if (video.shape[3] + 1) // 2 >= (video.shape[4] + 1) // 2 else 4
    length = video.shape[axis]
    regions = selflift_tile_regions(length, plan["tiles"] if plan is not None else n_tiles)
    if len(regions) == 1:
        return executor(streams, timestep, context, transformer_options, minimax_payload=minimax_payload, **kwargs)
    if kwargs.get("control") is not None:
        raise ValueError("SelfLift: high-resolution H3 tiling does not support ControlNet")
    # Keep the stitched accumulator on CPU so previous tiles do not remain on
    # the accelerator while the next tile is evaluated.
    video_output = torch.zeros(video.shape, dtype=torch.float32, device="cpu")
    audio_output = torch.zeros(audio.shape, dtype=torch.float32, device="cpu")
    for (start, end), window in zip(regions, _tile_windows(regions, length)):
        tile = video.narrow(axis, start, end - start).contiguous()
        payload = _tile_payload(minimax_payload or {}, context, video, audio, axis, start, end)
        tile_args = kwargs
        video_mask = kwargs.get("denoise_mask")
        if video_mask is not None and video_mask.shape[axis] != 1:
            tile_args = {**kwargs, "denoise_mask": video_mask.narrow(axis, start, end - start)}
        predicted_video, predicted_audio = executor(
            [tile, audio], timestep, context, transformer_options.copy(), minimax_payload=payload, **tile_args
        )
        window_shape = [1] * video.ndim
        window_shape[axis] = end - start
        video_output.narrow(axis, start, end - start).addcmul_(predicted_video.to(video_output), window.view(window_shape))
        # Every tile predicts the same audio timeline. Average its denoiser predictions
        # by each tile's share of the stitched picture before the single Euler update.
        audio_output.add_(predicted_audio.to(audio_output), alpha=window.sum().item() / length)
        del tile, payload, predicted_video, predicted_audio
    return [video_output.to(video), audio_output.to(audio)]


def _condition_elements(condition: Dict[str, Any], tile_height: int, tile_width: int, channels: int) -> int:
    text = condition.get("cross_attn")
    elements = text.shape[-2] * channels * 4 if text is not None else 0
    for keyframe in condition.get("minimax_keyframes") or []:
        latent = keyframe.get("latent")
        if latent is not None:
            elements += latent.shape[1] * latent.shape[2] * tile_height * tile_width
        audio = keyframe.get("audio_latent")
        if audio is not None:
            elements += math.prod(audio.shape[1:])
    for reference in condition.get("minimax_refs") or []:
        latent = reference.get("latent")
        if latent is not None:
            shape = latent.shape
            elements += shape[1] * shape[2] * ((shape[3] + 1) // 2 * 2) * ((shape[4] + 1) // 2 * 2)
        audio = reference.get("audio_latent")
        if audio is not None:
            elements += math.prod(audio.shape[1:])
    return elements


def _budget(
    model: ModelPatcher,
    noise_shape: Sequence[int],
    conds: Dict[str, Any],
    latent_shapes: Sequence[Sequence[int]],
    regions: Sequence[Tuple[int, int]],
    axis: int,
) -> Tuple[Tuple[int, int, int], Tuple[int, ...], int, float, float]:
    video_shape, audio_shape = latent_shapes
    full_elements = math.prod(video_shape[1:]) + math.prod(audio_shape[1:])
    tile_shape = list(video_shape)
    tile_shape[axis] = max(end - start for start, end in regions)
    tile_shape[3] = (tile_shape[3] + 1) // 2 * 2
    tile_shape[4] = (tile_shape[4] + 1) // 2 * 2
    tile_elements = math.prod(tile_shape[1:]) + math.prod(audio_shape[1:])
    condition_elements = max(
        (
            _condition_elements(condition, tile_shape[3], tile_shape[4], video_shape[1])
            for group in conds.values()
            for condition in (group or [])
        ),
        default=0,
    )
    buffer_bytes = full_elements * 4 * 8
    bytes_per_element = model.model.memory_required((1, 1, 1))
    budget_elements = tile_elements + condition_elements + math.ceil(buffer_bytes / bytes_per_element)
    budget_shape = (noise_shape[0], 1, budget_elements)
    preferred, minimum = comfy.sampler_helpers.estimate_memory(model, budget_shape, conds)
    return budget_shape, tuple(tile_shape), buffer_bytes, preferred, minimum


def _prepare_tiled_sampling(
    executor: WrapperExecutor,
    model: ModelPatcher,
    noise_shape: Sequence[int],
    conds: Dict[str, Any],
    model_options: Optional[Dict[str, Any]] = None,
    force_full_load: bool = False,
    force_offload: bool = False,
    *,
    latent_shapes: Sequence[Sequence[int]],
    plan: Optional[Dict[str, int]] = None,
) -> Any:
    video_shape, audio_shape = latent_shapes
    axis = 3 if (video_shape[3] + 1) // 2 >= (video_shape[4] + 1) // 2 else 4
    full_elements = math.prod(video_shape[1:]) + math.prod(audio_shape[1:])
    if tuple(noise_shape) != (video_shape[0], 1, full_elements):
        raise ValueError("SelfLift: tiled memory planning received a different latent shape than the sampling input")
    count = 2
    if plan is not None:
        available = _available_workspace(model)
        for count in range(1, 9):
            regions = selflift_tile_regions(video_shape[axis], count)
            _, _, _, _, minimum = _budget(model, noise_shape, conds, latent_shapes, regions, axis)
            if minimum <= available:
                break
        count = len(regions)
        plan["tiles"] = count
        _LOGGER.info(
            "[SelfLift tiling plan] axis=%s tiles=%d target=%.2f MiB estimate_fits=%s",
            "H" if axis == 3 else "W",
            plan["tiles"],
            available / 2**20,
            minimum <= available,
        )
    regions = selflift_tile_regions(video_shape[axis], count)
    if len(regions) == 1 or force_offload:
        return executor(
            model, noise_shape, conds, model_options=model_options, force_full_load=force_full_load, force_offload=force_offload
        )
    budget_shape, tile_shape, buffer_bytes, preferred, minimum = _budget(model, noise_shape, conds, latent_shapes, regions, axis)
    _LOGGER.info(
        "[SelfLift tiling memory] largest_tile=%s full_audio=%s full_state_buffers=%.2f MiB "
        "minimum=%.2f MiB preferred=%.2f MiB (ComfyUI estimates; additional models and reserves excluded)",
        tuple(tile_shape),
        audio_shape,
        buffer_bytes * noise_shape[0] / 2**20,
        minimum / 2**20,
        preferred / 2**20,
    )
    return executor(model, budget_shape, conds, model_options=model_options, force_full_load=force_full_load, force_offload=force_offload)


def _available_workspace(model: ModelPatcher) -> float:
    manager = comfy.model_management
    free = manager.get_free_memory(model.load_device)
    reclaimable = 0
    seen = set()
    for loaded in manager.loaded_models():
        patcher = loaded if callable(getattr(loaded, "loaded_size", None)) else loaded.model
        load_device = getattr(patcher, "load_device", None)
        identity = id(patcher.model)
        if load_device == model.load_device and identity not in seen:
            seen.add(identity)
            size_fn = getattr(patcher, "loaded_size", None)
            if callable(size_fn):
                reclaimable += size_fn()
    pool = min(manager.get_total_memory(model.load_device), free + reclaimable)
    weights = min(model.model_size(), pool * manager.MIN_WEIGHT_MEMORY_RATIO)
    available = max(0, pool - weights - manager.minimum_inference_memory())
    _LOGGER.info(
        "[SelfLift tiling capacity] free=%.2f MiB reclaimable_weights=%.2f MiB weight_allowance=%.2f MiB workspace=%.2f MiB",
        free / 2**20,
        reclaimable / 2**20,
        weights / 2**20,
        available / 2**20,
    )
    return available


def tiled_model(model: ModelPatcher, latent_shapes: Sequence[Sequence[int]]) -> ModelPatcher:
    """Clone the H3 model with per-sampling memory planning and tiled forward passes."""
    if not isinstance(model.model, comfy.model_base.MiniMaxH3):
        raise ValueError("SelfLift: high-resolution tiling requires a MiniMax H3 model")  # noqa: TRY004 - preserve the upstream validation contract
    if len(latent_shapes) != 2 or len(latent_shapes[0]) != 5 or len(latent_shapes[1]) != 4:
        raise ValueError("SelfLift: high-resolution tiling requires H3 video and audio latent streams")
    plan = {}
    patched = model.clone()
    patched.add_wrapper_with_key(
        comfy.patcher_extension.WrappersMP.DIFFUSION_MODEL, "selflift_high_resolution_tiling", partial(_tiled_forward, plan=plan)
    )
    patched.add_wrapper_with_key(
        comfy.patcher_extension.WrappersMP.PREPARE_SAMPLING,
        "selflift_high_resolution_tiling",
        partial(_prepare_tiled_sampling, latent_shapes=tuple(tuple(shape) for shape in latent_shapes), plan=plan),
    )
    return patched
