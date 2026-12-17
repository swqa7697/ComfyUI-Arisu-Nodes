"""MiniMax H3 V3 nodes.

Importing this module requires ComfyUI's source tree and virtual environment
(``comfy_api`` pulls in torch). Keep ComfyUI-free logic in ``core.py``.

The tensor helpers mirror ``comfy_extras/nodes_minimax_h3.py`` (v0.34.5) rather
than importing its underscore-private names, so a ComfyUI rename cannot break
the pack at import time. Keyframes are fitted to the canvas with **Resize
Image**'s geometry (``common.core.resize_plan``) and pixel path
(``common.nodes.apply_resize_plan``), as the per-keyframe settings say.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import stat
import struct
from dataclasses import asdict
from functools import partial
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, Union

import comfy.memory_management
import comfy.model_management
import comfy.nested_tensor
import comfy.sd
import comfy.storage
import comfy.utils
import folder_paths
import node_helpers
import torch
from comfy_api.latest import io
from nodes import MAX_RESOLUTION, UNETLoader
from PIL import Image
from safetensors import safe_open

from ..common.core import CROP_POSITIONS, DEFAULT_PAD_COLOR, KEYFRAME_MODES, RESIZE_METHODS, FrameFit, resize_plan
from ..common.nodes import apply_resize_plan, pad_color_error
from ..common.paths import image_roots
from . import workbench_execution
from .core import (
    ASPECT_RATIO_LABELS,
    AUDIO_CHANNELS,
    AUDIO_LATENT_CHANNELS,
    CANVAS_MULTIPLE,
    EMPTY_RESOURCES,
    FRAME_TAG_MODES,
    H3_HEADER_LIMIT,
    H3_WEIGHT_DTYPES,
    MAX_MOTION_CLIP,
    MOTION_CLIP_INDEX_ID,
    MOTION_WINDOWS,
    REF_IMAGE_SIZE_MODES,
    VIDEO_LATENT_CHANNELS,
    H3Plan,
    H3Source,
    MotionFootageError,
    PreparationError,
    ResourceBundle,
    VideoSettings,
    align_clip_frames,
    canvas_from_megapixels,
    frame_needs_resize,
    frames_for_duration,
    h3_architecture,
    h3_header,
    h3_plan,
    h3_selection,
    keyframe_canvases,
    latent_size,
    motion_clip_indices,
    motion_tail,
    order_picture_items,
    parse_resources,
    qwen_sample_indices,
    qwen_timestamps,
    ref_image_canvas,
    ref_video_canvas,
    scaled_canvas,
    soundtrack_key,
    temporal_shape,
    unpack_video_settings,
    validate_bundle,
    video_latent_t,
)
from .director import EMPTY_FILM, parse_document, segment_snapshot
from .director_media import render_fingerprint, render_outputs
from .media import build_bundle, read_audio, read_image, read_video, source_fingerprint, validate_source
from .selflift_guides import has_pinned_head, masked_motion_prefix
from .selflift_sampling import finishes_denoising, progressive_sample
from .selflift_upscaler import learned_latent_lift, list_upscaler_models
from .workbench import Generation, Workbench, motion_key
from .workbench import service as workbench_service

# ComfyUI's public audio API replaces torchaudio; older releases still need it.
try:
    from comfy.audio import resample as _resample_audio
except ModuleNotFoundError as error:
    if error.name != "comfy.audio":
        raise
    from torchaudio.functional import resample as _resample_audio

RefItem = Dict[str, Any]
RefBlock = Dict[str, Any]
Conditioning = List[List[Any]]
# A keyframe before it is fitted to a canvas: (frames [1, H, W, C], how to fit them, resolved frame index).
KeyframeSource = Tuple[torch.Tensor, FrameFit, int]
_LOGGER = logging.getLogger(__name__)


def _h3_identity(path: str) -> Tuple[int, ...]:
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("H3 checkpoint must be a regular file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _h3_header_bytes(path: str) -> Tuple[bytes, Tuple[int, ...]]:
    before = _h3_identity(path)
    with open(path, "rb") as stream:
        size_bytes = stream.read(8)
        if len(size_bytes) != 8:
            raise ValueError("truncated H3 checkpoint header")
        length = int.from_bytes(size_bytes, "little")
        if not 0 < length <= H3_HEADER_LIMIT or length > before[2] - 8:
            raise ValueError("H3 checkpoint header is truncated or exceeds the 16 MiB limit")
        raw = stream.read(length)
    if len(raw) != length or before != _h3_identity(path):
        raise ValueError("H3 source changed during preparation; re-execute with the current files")
    return raw, before


def read_h3_source(path: str) -> H3Source:
    """Preflight a registered H3 file, reading only its header and small curve table."""
    if os.path.splitext(path)[1].lower() not in (".safetensors", ".sft"):
        raise ValueError("H3 Loader supports unsharded .safetensors and .sft checkpoints only")
    raw, identity = _h3_header_bytes(path)
    tensors, metadata = h3_header(raw, identity[2] - 8 - len(raw))
    representation, architecture = h3_architecture(tensors, metadata)
    if representation == "pruned":
        table = next(t for t in tensors if t.name == "adaln_t_table")
        with open(path, "rb") as stream:
            stream.seek(8 + len(raw) + table.start)
            values = stream.read(table.end - table.start)
        if len(values) != table.end - table.start or any(not math.isfinite(v[0]) for v in struct.iter_unpack("<f", values)):
            raise ValueError("pruned H3 curve table must contain finite F32 values")
    if identity != _h3_identity(path):
        raise ValueError("H3 source changed during preparation; re-execute with the current files")
    return H3Source(path, identity, hashlib.sha256(raw).hexdigest(), 8 + len(raw), tensors, metadata, representation, architecture)


def _validate_model_name(name: str, role: str):
    if not isinstance(name, str) or name not in folder_paths.get_filename_list("diffusion_models"):
        raise ValueError(f"{role}: select an installed diffusion_models checkpoint")
    # Registered model roots (including administrator symlinks) are authoritative.
    # Workflow paths never choose their own root or bypass the installed inventory.
    if (
        os.path.isabs(name.replace("\\", "/"))
        or "\x00" in name
        or name.startswith("~")
        or ":" in name
        or ".." in name.replace("\\", "/").split("/")
    ):
        raise ValueError(f"{role}: select a registered relative checkpoint name")


def _resolve_h3(name: str, role: str) -> H3Source:
    _validate_model_name(name, role)
    path = folder_paths.get_full_path("diffusion_models", name)
    if path is None:
        raise ValueError(f"{role}: checkpoint is missing; reselect an installed model")
    try:
        return read_h3_source(os.path.realpath(path))
    except (ValueError, OSError) as exc:
        _LOGGER.debug("H3 %s preflight failed", role, exc_info=True)
        message = str(exc) if isinstance(exc, ValueError) else "checkpoint could not be read; reselect an installed model"
        raise ValueError(f"{role}: {message}") from exc


def _check_h3_source(source: H3Source):
    try:
        raw, identity = _h3_header_bytes(source.path)
    except (OSError, ValueError) as exc:
        raise ValueError("H3 source changed or disappeared; re-execute with the current files") from exc
    if identity != source.identity or hashlib.sha256(raw).hexdigest() != source.digest:
        raise ValueError("H3 source changed since planning; re-execute with the current files")


def _h3_options(weight_dtype: str) -> Dict[str, Any]:
    if weight_dtype == "default":
        return {}
    dtype = torch.float8_e5m2 if weight_dtype == "fp8_e5m2" else torch.float8_e4m3fn
    return {"dtype": dtype, **({"fp8_optimizations": True} if weight_dtype == "fp8_e4m3fn_fast" else {})}


def load_h3_hybrid(plan: H3Plan, *, disable_dynamic: bool = False) -> Any:
    """Compose native tensor references and install an exact, tensor-free reload factory."""
    _check_h3_source(plan.base)
    _check_h3_source(plan.overlay)
    comfy.model_management.throw_exception_if_processing_interrupted()
    # Follow load_torch_file's branch order, including AIMDO + DISABLE_MMAP.
    strategy = "aimdo" if comfy.memory_management.aimdo_enabled else "owned-copy" if comfy.utils.DISABLE_MMAP else "mmap"
    _LOGGER.info(
        "H3 %s experimental %s blocks=%d..%d final=%s families=%d tensors=%d selected_tensor_bytes=%d storage=%s fingerprint=%s",
        plan.revision,
        plan.base.representation,
        plan.block_start,
        plan.block_end,
        "overlay" if plan.include_final else "base",
        len(plan.families),
        sum(map(len, plan.families)),
        plan.overlay_bytes,
        strategy,
        plan.fingerprint[:16],
    )
    base: Dict[str, torch.Tensor] = {}
    overlay: Dict[str, torch.Tensor] = {}
    model = None
    try:
        base, metadata = comfy.utils.load_torch_file(plan.base.path, return_metadata=True)
        _check_h3_source(plan.base)
        comfy.model_management.throw_exception_if_processing_interrupted()
        if strategy == "owned-copy":
            with safe_open(plan.overlay.path, framework="pt", device="cpu") as reader:
                for family in plan.families:
                    comfy.model_management.throw_exception_if_processing_interrupted()
                    for key in family:
                        copied = reader.get_tensor(key).to(device="cpu", copy=True)
                        comfy.storage.annotate_state_dict({key: copied}, plan.overlay.path)
                        base[key] = copied
                    del copied
        else:
            overlay = comfy.utils.load_torch_file(plan.overlay.path)
            selected = {key for family in plan.families for key in family}
            for key in list(overlay):
                if key not in selected:
                    del overlay[key]
            for family in plan.families:
                comfy.model_management.throw_exception_if_processing_interrupted()
                for key in family:
                    base[key] = overlay.pop(key)
        _check_h3_source(plan.base)
        _check_h3_source(plan.overlay)
        comfy.model_management.throw_exception_if_processing_interrupted()
        model = comfy.sd.load_diffusion_model_state_dict(
            base,
            model_options=_h3_options(plan.weight_dtype),
            metadata=metadata,
            disable_dynamic=disable_dynamic,
        )
        if model is None:
            raise ValueError("native ComfyUI detection failed for the composed H3 checkpoint; no native fallback was used")
        _check_h3_source(plan.base)
        _check_h3_source(plan.overlay)
        comfy.model_management.throw_exception_if_processing_interrupted()
        model.cached_patcher_init = (load_h3_hybrid, (plan,))
        return model
    except BaseException:
        # An exception traceback must not keep a successfully constructed model
        # alive when a final identity check or interruption rejects the invocation.
        model = None
        raise
    finally:
        overlay.clear()
        base.clear()


class ArisuMiniMaxH3ModelLoader(io.ComfyNode):
    """One stable MODEL output for native H3 loading and experimental raw AdaLN replacement."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        models = folder_paths.get_filename_list("diffusion_models")
        return io.Schema(
            node_id="ArisuMiniMaxH3ModelLoader",
            display_name="MiniMax H3 Model Loader",
            category="Arisu Nodes/MiniMax H3",
            description="Load one H3 checkpoint natively, or experimentally replace an inclusive range of complete AdaLN families.",
            inputs=[
                io.DynamicCombo.Input(
                    "mode",
                    options=[
                        io.DynamicCombo.Option("native", []),
                        io.DynamicCombo.Option(
                            "hybrid",
                            [
                                io.Combo.Input("overlay_model", options=models),
                                io.Int.Input(
                                    "block_start",
                                    default=25,
                                    min=0,
                                    max=49,
                                    tooltip="First block, zero-based and inclusive. Experimental; no range is universally better.",
                                ),
                                io.Int.Input("block_end", default=49, min=0, max=49, tooltip="Last block, zero-based and inclusive."),
                                io.Boolean.Input(
                                    "include_final_adaln",
                                    default=False,
                                    advanced=True,
                                    tooltip="Also use overlay's final AdaLN. Time representation and output heads remain on base.",
                                ),
                            ],
                        ),
                    ],
                ),
                io.Combo.Input("base_model", options=models),
                io.Combo.Input("weight_dtype", options=list(H3_WEIGHT_DTYPES), default="default", advanced=True),
            ],
            outputs=[io.Model.Output("model")],
        )

    @classmethod
    def fingerprint_inputs(cls, base_model: str, weight_dtype: str, mode: Dict[str, Any]) -> str:
        branch, start, end, final = h3_selection(mode, weight_dtype)
        if branch == "native":
            _validate_model_name(base_model, "base")
            path = folder_paths.get_full_path_or_raise("diffusion_models", base_model)
            return hashlib.sha256(repr((_h3_identity(path), weight_dtype)).encode()).hexdigest()
        base = _resolve_h3(base_model, "base")
        overlay = _resolve_h3(mode.get("overlay_model"), "overlay")
        return h3_plan(base, overlay, start, end, final, weight_dtype).fingerprint

    @classmethod
    def execute(cls, base_model: str, weight_dtype: str, mode: Dict[str, Any]) -> io.NodeOutput:
        branch, start, end, final = h3_selection(mode, weight_dtype)
        if branch == "native":
            _validate_model_name(base_model, "base")
            (model,) = UNETLoader().load_unet(base_model, weight_dtype)
            return io.NodeOutput(model)
        base = _resolve_h3(base_model, "base")
        overlay = _resolve_h3(mode.get("overlay_model"), "overlay")
        plan = h3_plan(base, overlay, start, end, final, weight_dtype)
        return io.NodeOutput(load_h3_hybrid(plan))


# References are lanczos-stretched to their canvas, as the stock node does.
STRETCH_FIT = FrameFit("lanczos", "stretch", DEFAULT_PAD_COLOR, "center")
_KEYFRAME_METHOD_TOOLTIP = (
    "Keyframes dialog. How the {label} is resampled; lanczos is the sharpest for photos, nearest-exact keeps hard edges."
)
_KEYFRAME_MODE_TOOLTIP = (
    "Keyframes dialog. How the {label} reaches the canvas: crop cuts it to the canvas aspect first, pad fits it inside and fills "
    "the rest with its pad colour, stretch ignores the aspect ratio. The canvas is always exactly width x height."
)
_KEYFRAME_PAD_COLOR_TOOLTIP = (
    "Keyframes dialog. The pad fill of the {label}: r, g, b (0-255, or 0.0-1.0 with a decimal point), #rrggbb, one grey value, "
    "or a colour name."
)
_KEYFRAME_POSITION_TOOLTIP = "Keyframes dialog. Where the {label} stays: the region kept in crop, the side it sits on in pad."
_KEYFRAME_TOOLTIP = (
    "Keyframe pinned at {where}; fitted to the canvas as its keyframes dialog settings say (lanczos, crop, center by default)."
)


def fit_frames(image: torch.Tensor, width: int, height: int, fit: FrameFit) -> torch.Tensor:
    """Fit an image batch to ``width`` x ``height`` as ``fit`` says, skipping the resize when it already matches.

    ComfyUI's lanczos path round-trips through 8-bit images even at the same
    size, so a batch that already has the canvas size is passed through as is,
    minus any alpha channel. Otherwise ``core.resize_plan`` works out the crop,
    scale and pad on the model's 32-pixel canvas grid and ``apply_resize_plan``
    moves the pixels.

    Args:
        image: Frames shaped ``[B, H, W, C]`` in the 0-1 range.
        width: Canvas width in pixels.
        height: Canvas height in pixels.
        fit: The resampler, mode, pad colour and crop position.

    Returns:
        Frames shaped ``[B, height, width, 3]``.

    Raises:
        ValueError: For a mode outside ``KEYFRAME_MODES``; a keyframe must land on exactly the canvas.
    """
    if fit.mode not in KEYFRAME_MODES:
        raise ValueError(f"unknown keyframe mode {fit.mode!r}")
    if not frame_needs_resize(image.shape, width, height):
        return image[..., :3]
    plan = resize_plan((image.shape[2], image.shape[1]), width, height, fit.mode, fit.crop_position, CANVAS_MULTIPLE)
    return apply_resize_plan(image[..., :3], plan, fit.resize_method, fit.pad_color)


def encode_ref_audio(audio_vae: comfy.sd.VAE, audio: Dict[str, Any]) -> Tuple[torch.Tensor, int]:
    """Encode the first waveform of an AUDIO value with the H3 audio VAE.

    Args:
        audio_vae: The MiniMax H3 audio VAE.
        audio: ``{"waveform": [B, C, L], "sample_rate": int}``.

    Returns:
        ``(latent, latent_t)``: the ``[1, 32, 2, T]`` audio latent and its length ``T``.
    """
    waveform = audio["waveform"]
    sample_rate = audio["sample_rate"]
    vae_sample_rate = getattr(audio_vae, "audio_sample_rate", 32000)
    if sample_rate != vae_sample_rate:
        waveform = _resample_audio(waveform, sample_rate, vae_sample_rate)
    z = audio_vae.encode(waveform[:1].movedim(1, -1))
    return z, z.shape[-1]


def empty_av_latent(width: int, height: int, length: int) -> Tuple[Dict[str, Any], int]:
    """Build the zero AV latent pair for a generation and report its aligned frame count.

    Args:
        width: Canvas width in pixels, a multiple of 32.
        height: Canvas height in pixels, a multiple of 32.
        length: Requested frame count at 24 fps.

    Returns:
        ``(latent, frame_count)``: a LATENT dict whose ``samples`` is a
        ``NestedTensor`` of video ``[1, 24, T, H/16, W/16]`` and audio
        ``[1, 32, 2, T40]``, and the frame count snapped to the 17k+5 grid.
    """
    frame_count, latent_t, audio_t = temporal_shape(length)
    latent_h, latent_w = latent_size(width, height)
    device = comfy.model_management.intermediate_device()
    video = torch.zeros([1, VIDEO_LATENT_CHANNELS, latent_t, latent_h, latent_w], device=device)
    audio = torch.zeros([1, AUDIO_LATENT_CHANNELS, AUDIO_CHANNELS, audio_t], device=device)
    return {"samples": comfy.nested_tensor.NestedTensor((video, audio))}, frame_count


def _require_audio_vae(audio_vae: Optional[comfy.sd.VAE]) -> comfy.sd.VAE:
    if audio_vae is None:
        raise ValueError("encoding reference audio needs the audio_vae input")
    return audio_vae


def _encode_ref_images(
    vae: Any, ref_images: Dict[str, Optional[torch.Tensor]], canvases: Sequence[Tuple[int, int]], ref_image_size: str
) -> Tuple[List[RefItem], List[List[RefBlock]]]:
    """Encode the reference images for every canvas, once per distinct size.

    Returns the tokenizer items for the first canvas (the prompt is encoded
    once) and one block list per canvas. A block is shared between canvases
    whenever ``ref_image_canvas`` yields the same size for both, which is
    always the case for ``"max"`` and for references smaller than the canvas.
    """
    items: List[RefItem] = []
    blocks_per_canvas: List[List[RefBlock]] = [[] for _ in canvases]
    for img in ref_images.values():
        if img is None:
            continue
        encoded: Dict[Tuple[int, int], RefBlock] = {}
        for canvas_blocks, (canvas_w, canvas_h) in zip(blocks_per_canvas, canvases):
            size = ref_image_canvas(img.shape[2], img.shape[1], canvas_w, canvas_h, ref_image_size)
            block = encoded.get(size)
            if block is None:
                resized = fit_frames(img[:1], size[0], size[1], STRETCH_FIT)
                if not encoded:
                    # the text encoder sees the reference at the generation canvas only
                    items.append({"type": "image", "data": resized})
                latent_h, latent_w = latent_size(size[0], size[1])
                block = {"kind": "image", "latent_h": latent_h, "latent_w": latent_w, "latent": vae.encode(resized)}
                encoded[size] = block
            canvas_blocks.append(block)
    return items, blocks_per_canvas


def _encode_ref_videos(
    vae: Any,
    audio_vae: Optional[comfy.sd.VAE],
    ref_videos: Dict[str, Optional[torch.Tensor]],
    ref_video_audios: Dict[str, Optional[Dict[str, Any]]],
    frame_count: int,
) -> Tuple[List[RefItem], List[RefBlock]]:
    items: List[RefItem] = []
    blocks: List[RefBlock] = []
    for name, video_frames in ref_videos.items():
        if video_frames is None:
            continue
        # index-paired soundtrack: ref_video_audio_N belongs to ref_video_N
        soundtrack = ref_video_audios.get(soundtrack_key(name))
        canvas_w, canvas_h = ref_video_canvas(video_frames.shape[2], video_frames.shape[1])
        n_frames = align_clip_frames(video_frames.shape[0], frame_count)
        frames = fit_frames(video_frames[:n_frames], canvas_w, canvas_h, STRETCH_FIT)
        z = vae.encode(frames)
        audio_latent: Optional[torch.Tensor] = None
        ref_audio_t = 0
        if soundtrack is not None:
            audio_latent, ref_audio_t = encode_ref_audio(_require_audio_vae(audio_vae), soundtrack)
            # the soundtrack gets its own <Audio j> label, emitted before <Video k>
            items.append({"type": "audio"})
        # Qwen sees the video at 2 fps with timestamps
        sample_idx = qwen_sample_indices(n_frames)
        items.append({"type": "video", "data": frames[sample_idx], "timestamps": qwen_timestamps(len(sample_idx))})
        latent_h, latent_w = latent_size(canvas_w, canvas_h)
        blocks.append(
            {
                "kind": "video_audio" if ref_audio_t else "video",
                "latent_t": z.shape[2],
                "latent_h": latent_h,
                "latent_w": latent_w,
                "ref_audio_t": ref_audio_t,
                "latent": z,
                "audio_latent": audio_latent,
            }
        )
    return items, blocks


def _encode_ref_audios(
    audio_vae: Optional[comfy.sd.VAE], ref_audios: Dict[str, Optional[Dict[str, Any]]]
) -> Tuple[List[RefItem], List[RefBlock]]:
    items: List[RefItem] = []
    blocks: List[RefBlock] = []
    for audio in ref_audios.values():
        if audio is None:
            continue
        audio_latent, ref_audio_t = encode_ref_audio(_require_audio_vae(audio_vae), audio)
        items.append({"type": "audio"})
        # audio-only blocks carry no "latent" key at all; the model checks for its presence
        blocks.append({"kind": "audio", "ref_audio_t": ref_audio_t, "audio_latent": audio_latent})
    return items, blocks


def _keyframe_sources(
    first_frame: Optional[torch.Tensor], first_fit: FrameFit, last_frame: Optional[torch.Tensor], last_fit: FrameFit, frame_count: int
) -> List[KeyframeSource]:
    sources: List[KeyframeSource] = []
    if first_frame is not None:
        sources.append((first_frame[:1], first_fit, 0))
    if last_frame is not None:
        sources.append((last_frame[:1], last_fit, frame_count - 1))
    return sources


def _fit_keyframes(sources: Sequence[KeyframeSource], width: int, height: int) -> List[torch.Tensor]:
    return [fit_frames(img, width, height, fit) for img, fit, _index in sources]


def encode_hybrid(
    clip: Any,
    vae: Any,
    audio_vae: Optional[comfy.sd.VAE],
    prompt: str,
    canvases: Sequence[Tuple[int, int]],
    length: int,
    ref_image_size: str,
    frame_picture_tags: str,
    first_frame: Optional[torch.Tensor],
    last_frame: Optional[torch.Tensor],
    first_fit: FrameFit,
    last_fit: FrameFit,
    ref_images: Dict[str, Optional[torch.Tensor]],
    ref_videos: Dict[str, Optional[torch.Tensor]],
    ref_video_audios: Dict[str, Optional[Dict[str, Any]]],
    ref_audios: Dict[str, Optional[Dict[str, Any]]],
) -> Tuple[List[Conditioning], Dict[str, Any]]:
    """Build the hybrid fl2va + ref2va conditioning, once per keyframe canvas.

    The prompt is tokenized and encoded once, with the keyframes and
    references presented on the generation canvas. Every canvas then gets its
    own conditioning sharing those text embeddings, with the keyframes encoded
    at that canvas and the reference images sized for it. Reference videos and
    audio never depend on the canvas, so their blocks are shared.

    Args:
        clip: The MiniMax H3 text encoder.
        vae: The video VAE.
        audio_vae: The audio VAE, or ``None`` when no audio reference is connected.
        prompt: The prompt text.
        canvases: ``(width, height)`` per conditioning; the first is the
            generation canvas the latent is built for.
        length: Requested frame count at 24 fps.
        ref_image_size: One of ``REF_IMAGE_SIZE_MODES``.
        frame_picture_tags: One of ``FRAME_TAG_MODES``.
        first_frame: Optional keyframe pinned at frame 0.
        last_frame: Optional keyframe pinned at the last frame.
        first_fit: How ``first_frame`` is fitted to each canvas.
        last_fit: How ``last_frame`` is fitted to each canvas.
        ref_images: Autogrow slot dict of reference images.
        ref_videos: Autogrow slot dict of reference clips.
        ref_video_audios: Autogrow slot dict of reference clip soundtracks.
        ref_audios: Autogrow slot dict of standalone reference audios.

    Returns:
        ``(conditionings, latent)``: one conditioning per canvas, in order, and
        the empty AV latent for the generation canvas.
    """
    width, height = canvases[0]
    latent, frame_count = empty_av_latent(width, height, length)

    sources = _keyframe_sources(first_frame, first_fit, last_frame, last_fit, frame_count)
    base_frames = _fit_keyframes(sources, width, height)
    frame_items: List[RefItem] = [{"type": "image", "data": img} for img in base_frames]

    picture_items, image_blocks = _encode_ref_images(vae, ref_images, canvases, ref_image_size)
    video_items, video_blocks = _encode_ref_videos(vae, audio_vae, ref_videos, ref_video_audios, frame_count)
    audio_items, audio_blocks = _encode_ref_audios(audio_vae, ref_audios)

    # Presentation order: pictures, then videos (each soundtrack right before its
    # video), then standalone audio. The frames are presentation-only here; they
    # reach the model as keyframes, not as reference blocks.
    ref_items = order_picture_items(frame_picture_tags, frame_items, picture_items) + video_items + audio_items

    tokens = clip.tokenize(prompt, minimax_ref_items=ref_items)
    cond = clip.encode_from_tokens_scheduled(tokens)

    conds: List[Conditioning] = []
    for i, (canvas_w, canvas_h) in enumerate(canvases):
        frames = base_frames if i == 0 else _fit_keyframes(sources, canvas_w, canvas_h)
        ref_blocks = image_blocks[i] + video_blocks + audio_blocks
        values: Dict[str, Any] = {"minimax_refs": ref_blocks} if ref_blocks else {}
        if sources:
            keyframes = [{"resolved_frame_index": index, "latent": vae.encode(img)} for img, (_src, _fit, index) in zip(frames, sources)]
            values["minimax_keyframes"] = keyframes
            # Motion Context may replace a frame at the same index. Associate its pixels
            # with the actual encoded guide so SelfLift only reuses a surviving source.
            values["arisu_keyframe_pixels"] = [(kf["latent"], img) for kf, img in zip(keyframes, frames)]
        conds.append(node_helpers.conditioning_set_values(cond, values) if values else cond)
    return conds, latent


def _hybrid_inputs_head() -> List[io.Input]:
    return [
        io.Clip.Input("clip"),
        io.Vae.Input("vae", tooltip="Video VAE; encodes keyframes and visual references."),
        io.Vae.Input(
            "audio_vae",
            optional=True,
            tooltip="Audio VAE, needed only when a reference audio or a reference video soundtrack is connected.",
        ),
        io.Custom("ARISU_MINIMAX_H3_VIDEO_SETTINGS").Input(
            "video_settings",
            optional=True,
            tooltip=(
                "Bundle from a MiniMax H3 Video Settings node. Overrides width, height and length, and the target size "
                "when it carries one; the frontend greys those widgets while it is wired or advertised."
            ),
        ),
        io.Custom("ARISU_MINIMAX_H3_RESOURCES").Input("resources", optional=True),
        io.String.Input("prompt", multiline=True, dynamic_prompts=True),
        io.Int.Input("width", default=1344, min=32, max=MAX_RESOLUTION, step=32),
        io.Int.Input("height", default=768, min=32, max=MAX_RESOLUTION, step=32),
    ]


def _keyframe_fit_inputs(prefix: str) -> List[io.Input]:
    """The four **Resize Image** settings of one keyframe, ordinary inputs the frontend hides behind the keyframes button.

    Args:
        prefix: The keyframe input's id, ``first_frame`` or ``last_frame``.

    Returns:
        The resampler, mode, pad colour and crop position inputs named ``<prefix>_<setting>``.
    """
    label = prefix.replace("_", " ")
    return [
        io.Combo.Input(
            f"{prefix}_resize_method", options=list(RESIZE_METHODS), default="lanczos", tooltip=_KEYFRAME_METHOD_TOOLTIP.format(label=label)
        ),
        io.Combo.Input(f"{prefix}_mode", options=list(KEYFRAME_MODES), default="crop", tooltip=_KEYFRAME_MODE_TOOLTIP.format(label=label)),
        io.String.Input(f"{prefix}_pad_color", default=DEFAULT_PAD_COLOR, tooltip=_KEYFRAME_PAD_COLOR_TOOLTIP.format(label=label)),
        io.Combo.Input(
            f"{prefix}_crop_position",
            options=list(CROP_POSITIONS),
            default="center",
            tooltip=_KEYFRAME_POSITION_TOOLTIP.format(label=label),
        ),
    ]


def _validate_keyframe_fits(
    first_frame_mode: Optional[str],
    first_frame_pad_color: Optional[str],
    last_frame_mode: Optional[str],
    last_frame_pad_color: Optional[str],
) -> Union[bool, str]:
    """Refuse a keyframe pad colour its ``pad`` mode cannot fill with; ``None`` values are linked inputs the executor skips."""
    error = pad_color_error(first_frame_mode, first_frame_pad_color) or pad_color_error(last_frame_mode, last_frame_pad_color)
    return True if error is None else error


def _hybrid_inputs_tail() -> List[io.Input]:
    return [
        io.Int.Input(
            "length",
            default=124,
            min=5,
            max=3600,
            step=17,
            tooltip="Frame count at 24 fps, snapped up to the model's 17k+5 grid (124 = ~5s; trained range is ~124-362).",
        ),
        io.Combo.Input(
            "ref_image_size",
            options=list(REF_IMAGE_SIZE_MODES),
            default="match",
            tooltip=(
                "Reference image sizing. 'match' scales each ref (down only, keeping aspect) to the generation's "
                "pixel area; 'max' uses the reference pipeline's 2048px short edge for best identity fidelity. "
                "Reference tokens ride through every sampling step, so 'max' can be several times slower."
            ),
        ),
        io.Combo.Input(
            "frame_picture_tags",
            options=list(FRAME_TAG_MODES),
            default="after_refs",
            tooltip=(
                "How the first/last frames appear to the text encoder. 'after_refs': reference images keep "
                "<Picture 1..n> and the frames follow as <Picture n+1..>. 'before_refs': the frames take "
                "<Picture 1..> and references are numbered after them. 'none': the frames only pin the video "
                "and are invisible to the prompt."
            ),
        ),
        io.Image.Input("first_frame", optional=True, tooltip=_KEYFRAME_TOOLTIP.format(where="frame 0")),
        io.Image.Input("last_frame", optional=True, tooltip=_KEYFRAME_TOOLTIP.format(where="the last frame")),
        *_keyframe_fit_inputs("first_frame"),
        *_keyframe_fit_inputs("last_frame"),
        io.Autogrow.Input(
            "ref_images",
            optional=True,
            template=io.Autogrow.TemplatePrefix(
                input=io.Image.Input("ref_image", tooltip="Reference image (downscaled to 2048 short edge if larger, never upscaled)"),
                prefix="ref_image_",
                min=0,
                max=9,
            ),
        ),
        io.Autogrow.Input(
            "ref_videos",
            optional=True,
            template=io.Autogrow.TemplatePrefix(
                input=io.Image.Input("ref_video", tooltip="Reference video frames at 24 fps (2-15s)"),
                prefix="ref_video_",
                min=0,
                max=3,
            ),
        ),
        io.Autogrow.Input(
            "ref_video_audios",
            optional=True,
            template=io.Autogrow.TemplatePrefix(
                input=io.Audio.Input("ref_video_audio", tooltip="Soundtrack of the same-numbered reference video"),
                prefix="ref_video_audio_",
                min=0,
                max=3,
            ),
        ),
        io.Autogrow.Input(
            "ref_audios",
            optional=True,
            template=io.Autogrow.TemplatePrefix(
                input=io.Audio.Input("ref_audio", tooltip="Standalone reference audio"),
                prefix="ref_audio_",
                min=0,
                max=3,
            ),
        ),
    ]


class ArisuMiniMaxH3HybridToVideo(io.ComfyNode):
    """fl2va and ref2va in one conditioning: first/last keyframes plus references.

    ComfyUI's stock nodes set either ``minimax_keyframes`` (Image to Video) or
    ``minimax_refs`` (Reference to Video) and each builds its own latent, so
    they cannot be chained. The model already packs both, keyframes first, so
    this node sets both keys on one conditioning and returns one AV latent.
    """

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare the node's id, category, inputs and outputs.

        Returns:
            The schema with the shared hybrid inputs and two outputs: the positive
            conditioning and the empty AV latent.
        """
        return io.Schema(
            node_id="ArisuMiniMaxH3HybridToVideo",
            display_name="MiniMax H3 Hybrid to Video",
            category="Arisu Nodes/MiniMax H3",
            description=(
                "MiniMax H3 conditioning with first/last keyframes and <Picture i> / <Video k> / <Audio j> "
                "references in one node. Outputs positive conditioning and the AV latent."
            ),
            inputs=[*_hybrid_inputs_head(), *_hybrid_inputs_tail()],
            outputs=[io.Conditioning.Output(display_name="positive"), io.Latent.Output(display_name="latent")],
        )

    @classmethod
    def execute(
        cls,
        clip: Any,
        vae: Any,
        prompt: str,
        width: int,
        height: int,
        length: int,
        ref_image_size: str,
        frame_picture_tags: str,
        first_frame_resize_method: str,
        first_frame_mode: str,
        first_frame_pad_color: str,
        first_frame_crop_position: str,
        last_frame_resize_method: str,
        last_frame_mode: str,
        last_frame_pad_color: str,
        last_frame_crop_position: str,
        audio_vae: Optional[comfy.sd.VAE] = None,
        first_frame: Optional[torch.Tensor] = None,
        last_frame: Optional[torch.Tensor] = None,
        ref_images: Optional[Dict[str, Optional[torch.Tensor]]] = None,
        ref_videos: Optional[Dict[str, Optional[torch.Tensor]]] = None,
        ref_video_audios: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
        ref_audios: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
        resources: Optional[ResourceBundle] = None,
        video_settings: Optional[VideoSettings] = None,
    ) -> io.NodeOutput:
        """Encode the hybrid conditioning and build the matching AV latent.

        Args:
            clip: The MiniMax H3 text encoder.
            vae: The video VAE.
            prompt: The prompt text.
            width: Generation canvas width in pixels.
            height: Generation canvas height in pixels.
            length: Requested frame count at 24 fps; snapped up to the model's 17k+5 grid.
            ref_image_size: One of ``REF_IMAGE_SIZE_MODES``.
            frame_picture_tags: One of ``FRAME_TAG_MODES``.
            first_frame_resize_method: One of ``RESIZE_METHODS``, for ``first_frame``.
            first_frame_mode: One of ``KEYFRAME_MODES``, for ``first_frame``.
            first_frame_pad_color: The ``pad`` fill of ``first_frame``; see ``core.parse_pad_color``.
            first_frame_crop_position: One of ``CROP_POSITIONS``, for ``first_frame``.
            last_frame_resize_method: Likewise, for ``last_frame``.
            last_frame_mode: Likewise.
            last_frame_pad_color: Likewise.
            last_frame_crop_position: Likewise.
            audio_vae: The audio VAE, or ``None`` when no audio reference is connected.
            first_frame: Optional keyframe pinned at frame 0.
            last_frame: Optional keyframe pinned at the last frame.
            ref_images: Autogrow slot dict of reference images.
            ref_videos: Autogrow slot dict of reference clips.
            ref_video_audios: Autogrow slot dict of reference clip soundtracks.
            ref_audios: Autogrow slot dict of standalone reference audios.
            resources: A Resource Studio bundle replacing every individual keyframe and reference input.
            video_settings: A Video Settings bundle whose canvas and length replace ``width``, ``height`` and ``length``.

        Returns:
            ``(positive, latent)``: the conditioning for the generation canvas and
            the empty AV latent built for it.
        """
        if video_settings is not None:
            width, height, length = video_settings.width, video_settings.height, video_settings.length
            frame_picture_tags = video_settings.frame_picture_tags or frame_picture_tags
        if resources is not None:
            first_frame, last_frame, ref_images, ref_videos, ref_video_audios, ref_audios = _consume_resources(
                resources, length, first_frame, last_frame, ref_images, ref_videos, ref_video_audios, ref_audios, audio_vae
            )
        conds, latent = encode_hybrid(
            clip,
            vae,
            audio_vae,
            prompt,
            [(width, height)],
            length,
            ref_image_size,
            frame_picture_tags,
            first_frame,
            last_frame,
            FrameFit(first_frame_resize_method, first_frame_mode, first_frame_pad_color, first_frame_crop_position),
            FrameFit(last_frame_resize_method, last_frame_mode, last_frame_pad_color, last_frame_crop_position),
            ref_images or {},
            ref_videos or {},
            ref_video_audios or {},
            ref_audios or {},
        )
        return io.NodeOutput(conds[0], latent)

    @classmethod
    def validate_inputs(
        cls,
        first_frame_mode: Optional[str] = None,
        first_frame_pad_color: Optional[str] = None,
        last_frame_mode: Optional[str] = None,
        last_frame_pad_color: Optional[str] = None,
        ref_images: Optional[Dict[str, Any]] = None,
        ref_videos: Optional[Dict[str, Any]] = None,
        ref_video_audios: Optional[Dict[str, Any]] = None,
        ref_audios: Optional[Dict[str, Any]] = None,
    ) -> Union[bool, str]:
        """Refuse a keyframe pad colour its ``pad`` mode cannot fill with.

        Args:
            first_frame_mode: The widget value; ``None`` when fed by a link, which the executor leaves out of validation.
            first_frame_pad_color: Likewise; only checked when the mode is ``pad`` or unknown.
            last_frame_mode: Likewise, for ``last_frame``.
            last_frame_pad_color: Likewise.
            ref_images: Autogrow group rebuilt by V3 after validation-input filtering; unused here.
            ref_videos: Likewise, for reference videos.
            ref_video_audios: Likewise, for reference video soundtracks.
            ref_audios: Likewise, for standalone audio.

        Returns:
            ``True`` when the run can go ahead, otherwise the error to show.
        """
        return _validate_keyframe_fits(first_frame_mode, first_frame_pad_color, last_frame_mode, last_frame_pad_color)


class ArisuMiniMaxH3HybridToVideoAdvanced(io.ComfyNode):
    """The hybrid node plus a second conditioning whose keyframes fit the upscaled video.

    In a two-sampler latent-upscale workflow the keyframe latents of the first
    pass are on the wrong spatial grid for the second sampler. Re-encoding the
    original pixel keyframes at the target size keeps them sharp, unlike
    resampling their latents.
    """

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare the node's id, category, inputs and outputs.

        Returns:
            The schema with the hybrid inputs plus ``target_width`` / ``target_height``,
            and three outputs: the positive conditioning for the generation canvas,
            the empty AV latent, and the positive conditioning for the upscaled canvas.
        """
        return io.Schema(
            node_id="ArisuMiniMaxH3HybridToVideoAdvanced",
            display_name="MiniMax H3 Hybrid to Video (Advanced)",
            category="Arisu Nodes/MiniMax H3",
            description=(
                "MiniMax H3 Hybrid to Video for two-sampler latent upscaling: also outputs a positive conditioning "
                "whose keyframes are encoded at target_width x target_height, for the sampler that refines the "
                "upscaled latent."
            ),
            inputs=[
                *_hybrid_inputs_head(),
                io.Int.Input(
                    "target_width",
                    default=2688,
                    min=32,
                    max=MAX_RESOLUTION,
                    step=32,
                    tooltip="Width of the upscaled video, as produced by the latent upscaler between the two samplers.",
                ),
                io.Int.Input(
                    "target_height",
                    default=1536,
                    min=32,
                    max=MAX_RESOLUTION,
                    step=32,
                    tooltip="Height of the upscaled video, as produced by the latent upscaler between the two samplers.",
                ),
                *_hybrid_inputs_tail(),
            ],
            outputs=[
                io.Conditioning.Output("positive"),
                io.Latent.Output("latent"),
                io.Conditioning.Output(
                    "positive_upscaled",
                    display_name="positive (upscaled)",
                    tooltip="Same prompt and references, with the keyframes encoded at target_width x target_height.",
                ),
            ],
        )

    @classmethod
    def execute(
        cls,
        clip: Any,
        vae: Any,
        prompt: str,
        width: int,
        height: int,
        target_width: int,
        target_height: int,
        length: int,
        ref_image_size: str,
        frame_picture_tags: str,
        first_frame_resize_method: str,
        first_frame_mode: str,
        first_frame_pad_color: str,
        first_frame_crop_position: str,
        last_frame_resize_method: str,
        last_frame_mode: str,
        last_frame_pad_color: str,
        last_frame_crop_position: str,
        audio_vae: Optional[comfy.sd.VAE] = None,
        first_frame: Optional[torch.Tensor] = None,
        last_frame: Optional[torch.Tensor] = None,
        ref_images: Optional[Dict[str, Optional[torch.Tensor]]] = None,
        ref_videos: Optional[Dict[str, Optional[torch.Tensor]]] = None,
        ref_video_audios: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
        ref_audios: Optional[Dict[str, Optional[Dict[str, Any]]]] = None,
        resources: Optional[ResourceBundle] = None,
        video_settings: Optional[VideoSettings] = None,
    ) -> io.NodeOutput:
        """Encode one conditioning per keyframe canvas and build the AV latent.

        Args:
            clip: The MiniMax H3 text encoder.
            vae: The video VAE.
            prompt: The prompt text.
            width: Generation canvas width in pixels.
            height: Generation canvas height in pixels.
            target_width: Width of the upscaled video the second sampler refines.
            target_height: Height of the upscaled video the second sampler refines.
            length: Requested frame count at 24 fps; snapped up to the model's 17k+5 grid.
            ref_image_size: One of ``REF_IMAGE_SIZE_MODES``.
            frame_picture_tags: One of ``FRAME_TAG_MODES``.
            first_frame_resize_method: One of ``RESIZE_METHODS``, for ``first_frame``.
            first_frame_mode: One of ``KEYFRAME_MODES``, for ``first_frame``.
            first_frame_pad_color: The ``pad`` fill of ``first_frame``; see ``core.parse_pad_color``.
            first_frame_crop_position: One of ``CROP_POSITIONS``, for ``first_frame``.
            last_frame_resize_method: Likewise, for ``last_frame``.
            last_frame_mode: Likewise.
            last_frame_pad_color: Likewise.
            last_frame_crop_position: Likewise.
            audio_vae: The audio VAE, or ``None`` when no audio reference is connected.
            first_frame: Optional keyframe pinned at frame 0.
            last_frame: Optional keyframe pinned at the last frame.
            ref_images: Autogrow slot dict of reference images.
            ref_videos: Autogrow slot dict of reference clips.
            ref_video_audios: Autogrow slot dict of reference clip soundtracks.
            ref_audios: Autogrow slot dict of standalone reference audios.
            resources: A Resource Studio bundle replacing every individual keyframe and reference input.
            video_settings: A Video Settings bundle whose canvas and length replace ``width``, ``height`` and
                ``length``, and whose target, when it carries one, replaces ``target_width`` and ``target_height``.

        Returns:
            ``(positive, latent, positive_target)``: the conditioning for the
            generation canvas, the empty AV latent built for it, and the conditioning
            whose keyframes are encoded at the target size. When the target size
            equals the generation size both conditionings are the same object.
        """
        if video_settings is not None:
            width, height, length = video_settings.width, video_settings.height, video_settings.length
            frame_picture_tags = video_settings.frame_picture_tags or frame_picture_tags
            if video_settings.target_width is not None and video_settings.target_height is not None:
                target_width, target_height = video_settings.target_width, video_settings.target_height
        if resources is not None:
            first_frame, last_frame, ref_images, ref_videos, ref_video_audios, ref_audios = _consume_resources(
                resources, length, first_frame, last_frame, ref_images, ref_videos, ref_video_audios, ref_audios, audio_vae
            )
        conds, latent = encode_hybrid(
            clip,
            vae,
            audio_vae,
            prompt,
            keyframe_canvases(width, height, target_width, target_height),
            length,
            ref_image_size,
            frame_picture_tags,
            first_frame,
            last_frame,
            FrameFit(first_frame_resize_method, first_frame_mode, first_frame_pad_color, first_frame_crop_position),
            FrameFit(last_frame_resize_method, last_frame_mode, last_frame_pad_color, last_frame_crop_position),
            ref_images or {},
            ref_videos or {},
            ref_video_audios or {},
            ref_audios or {},
        )
        # with a single canvas both conditionings are the same object: nothing was encoded twice
        return io.NodeOutput(conds[0], latent, conds[-1])

    @classmethod
    def validate_inputs(
        cls,
        first_frame_mode: Optional[str] = None,
        first_frame_pad_color: Optional[str] = None,
        last_frame_mode: Optional[str] = None,
        last_frame_pad_color: Optional[str] = None,
        ref_images: Optional[Dict[str, Any]] = None,
        ref_videos: Optional[Dict[str, Any]] = None,
        ref_video_audios: Optional[Dict[str, Any]] = None,
        ref_audios: Optional[Dict[str, Any]] = None,
    ) -> Union[bool, str]:
        """Refuse a keyframe pad colour its ``pad`` mode cannot fill with.

        Args:
            first_frame_mode: The widget value; ``None`` when fed by a link, which the executor leaves out of validation.
            first_frame_pad_color: Likewise; only checked when the mode is ``pad`` or unknown.
            last_frame_mode: Likewise, for ``last_frame``.
            last_frame_pad_color: Likewise.
            ref_images: Autogrow group rebuilt by V3 after validation-input filtering; unused here.
            ref_videos: Likewise, for reference videos.
            ref_video_audios: Likewise, for reference video soundtracks.
            ref_audios: Likewise, for standalone audio.

        Returns:
            ``True`` when the run can go ahead, otherwise the error to show.
        """
        return _validate_keyframe_fits(first_frame_mode, first_frame_pad_color, last_frame_mode, last_frame_pad_color)


def _settings_inputs_head() -> List[io.Input]:
    return [
        io.Combo.Input(
            "aspect_ratio",
            options=list(ASPECT_RATIO_LABELS),
            default="16:9 (Widescreen)",
            tooltip="Aspect ratio of the generation canvas.",
        ),
        io.Float.Input(
            "megapixels",
            default=1.0,
            min=0.1,
            max=16.0,
            step=0.1,
            tooltip=(
                "Pixel budget of the canvas in megapixels (1 MP = 1024 x 1024), rounded to multiples of 32. "
                "The stock 1344 x 768 canvas is about 0.98 MP."
            ),
        ),
    ]


def _settings_inputs_tail() -> List[io.Input]:
    return [
        io.Float.Input(
            "duration",
            default=5.0,
            min=0.2,
            max=150.0,
            step=0.1,
            tooltip="Clip length in seconds at 24 fps, snapped up to the model's 17k+5 frame grid (5.0 s = 124 frames).",
        ),
        io.Boolean.Input(
            "advertise_settings",
            default=False,
            tooltip=(
                "Drive every MiniMax H3 Hybrid to Video node in this graph through their video_settings input: their size and "
                "length widgets grey out at once and refuse links. Off by default. Read by the frontend; the outputs stay "
                "available either way."
            ),
        ),
    ]


def _settings_outputs_head() -> List[io.Output]:
    return [
        io.Int.Output("width", tooltip="Canvas width in pixels, a multiple of 32."),
        io.Int.Output("height", tooltip="Canvas height in pixels, a multiple of 32."),
        io.Int.Output("length", tooltip="Frame count on the 17k+5 grid, for the hybrid nodes' length input."),
    ]


def _settings_bundle_output() -> io.Output:
    return io.Custom("ARISU_MINIMAX_H3_VIDEO_SETTINGS").Output(
        "video_settings", tooltip="Every other output in one bundle, for the hybrid nodes' video_settings input."
    )


class ArisuMiniMaxH3VideoSettings(io.ComfyNode):
    """One place for the canvas and the clip length of a MiniMax H3 workflow.

    Replaces the aspect-ratio / megapixel / duration helper chains workflows
    build from generic math nodes, and with ``advertise_settings`` on hands the result
    to the hybrid nodes without a link.
    """

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare the node's id, category, inputs and outputs.

        Returns:
            The schema taking an aspect ratio, a pixel budget and a duration, and returning
            the bundle first, then width, height, length and the ratio label.
        """
        return io.Schema(
            node_id="ArisuMiniMaxH3VideoSettings",
            display_name="MiniMax H3 Video Settings",
            category="Arisu Nodes/MiniMax H3",
            description=(
                "Canvas size from an aspect ratio and a megapixel budget, and frame count from a duration in seconds, "
                "on MiniMax H3's grids. Wire video_settings into the hybrid nodes, or switch advertise_settings on and every "
                "MiniMax H3 Hybrid to Video node in this graph takes it automatically."
            ),
            inputs=[*_settings_inputs_head(), *_settings_inputs_tail()],
            outputs=[
                _settings_bundle_output(),
                *_settings_outputs_head(),
                io.Combo.Output("aspect_ratio", options=list(ASPECT_RATIO_LABELS)),
            ],
        )

    @classmethod
    def execute(cls, aspect_ratio: str, megapixels: float, duration: float, advertise_settings: bool) -> io.NodeOutput:
        """Derive the canvas and frame count.

        Args:
            aspect_ratio: One of ``ASPECT_RATIO_LABELS``.
            megapixels: Pixel budget in units of 1024 x 1024.
            duration: Clip length in seconds.
            advertise_settings: Frontend-only flag; the backend does not read it.

        Returns:
            ``(video_settings, width, height, length, aspect_ratio)``.
        """
        width, height = canvas_from_megapixels(aspect_ratio, megapixels)
        length = frames_for_duration(duration)
        return io.NodeOutput(VideoSettings(width, height, length, aspect_ratio), width, height, length, aspect_ratio)


class ArisuMiniMaxH3VideoSettingsUpscale(io.ComfyNode):
    """The video settings node plus the target size of a latent-upscale pass."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare the node's id, category, inputs and outputs.

        Returns:
            The settings schema with an ``upscale_factor`` input, the bundle first among the
            outputs, and the upscale factor and target size added to them.
        """
        return io.Schema(
            node_id="ArisuMiniMaxH3VideoSettingsUpscale",
            display_name="MiniMax H3 Video Settings (Upscale)",
            category="Arisu Nodes/MiniMax H3",
            description=(
                "MiniMax H3 Video Settings for two-sampler latent-upscale workflows: also derives the upscaled "
                "target size from an upscale factor, for the Advanced hybrid node and the latent upscaler."
            ),
            inputs=[
                *_settings_inputs_head(),
                io.Float.Input(
                    "upscale_factor",
                    default=2.0,
                    min=1.0,
                    max=8.0,
                    step=0.05,
                    tooltip="Factor of the latent upscaler between the two samplers; the target size is rounded to multiples of 32.",
                ),
                *_settings_inputs_tail(),
            ],
            outputs=[
                _settings_bundle_output(),
                *_settings_outputs_head(),
                io.Float.Output("upscale_factor", tooltip="The factor, for a latent upscaler's multiplier input."),
                io.Int.Output("target_width", tooltip="Upscaled width in pixels, a multiple of 32."),
                io.Int.Output("target_height", tooltip="Upscaled height in pixels, a multiple of 32."),
                io.Combo.Output("aspect_ratio", options=list(ASPECT_RATIO_LABELS)),
            ],
        )

    @classmethod
    def execute(
        cls, aspect_ratio: str, megapixels: float, upscale_factor: float, duration: float, advertise_settings: bool
    ) -> io.NodeOutput:
        """Derive the canvas, the upscaled target and the frame count.

        Args:
            aspect_ratio: One of ``ASPECT_RATIO_LABELS``.
            megapixels: Pixel budget in units of 1024 x 1024.
            upscale_factor: Factor of the latent upscale pass.
            duration: Clip length in seconds.
            advertise_settings: Frontend-only flag; the backend does not read it.

        Returns:
            ``(video_settings, width, height, length, upscale_factor, target_width, target_height, aspect_ratio)``.
        """
        width, height = canvas_from_megapixels(aspect_ratio, megapixels)
        target_width, target_height = scaled_canvas(width, height, upscale_factor)
        length = frames_for_duration(duration)
        bundle = VideoSettings(width, height, length, aspect_ratio, upscale_factor, target_width, target_height)
        return io.NodeOutput(bundle, width, height, length, upscale_factor, target_width, target_height, aspect_ratio)


class ArisuMiniMaxH3UnpackVideoSettings(io.ComfyNode):
    """Expose individual values from any MiniMax H3 Video Settings bundle."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare one settings input and scalar outputs for downstream nodes."""
        return io.Schema(
            node_id="ArisuMiniMaxH3UnpackVideoSettings",
            display_name="MiniMax H3 Unpack Video Settings",
            category="Arisu Nodes/MiniMax H3",
            description=(
                "Read individual values from Director Workbench or either Video Settings node. "
                "Length is the generation frame count at 24 fps, before continuation trimming. "
                "Without upscale settings, the factor is 1.0 and the target matches the canvas."
            ),
            inputs=[
                io.Custom("ARISU_MINIMAX_H3_VIDEO_SETTINGS").Input(
                    "video_settings", tooltip="Connect the video_settings output of Director Workbench or either Video Settings node."
                ),
            ],
            outputs=[
                *_settings_outputs_head(),
                io.Combo.Output("aspect_ratio", options=list(ASPECT_RATIO_LABELS)),
                io.Float.Output("upscale_factor", tooltip="Upscale factor from the bundle, or 1.0 when absent."),
                io.Int.Output("target_width", tooltip="Target width in pixels, or the canvas width when absent."),
                io.Int.Output("target_height", tooltip="Target height in pixels, or the canvas height when absent."),
            ],
        )

    @classmethod
    def execute(cls, video_settings: VideoSettings) -> io.NodeOutput:
        """Read the bundle without recalculating its canvas or frame count.

        Args:
            video_settings: The connected MiniMax H3 settings bundle.

        Returns:
            ``(width, height, length, aspect_ratio, upscale_factor, target_width, target_height)``.
        """
        return io.NodeOutput(*unpack_video_settings(video_settings))


class ArisuMiniMaxH3MotionContextClipIndex(io.ComfyNode):
    """Set both Motion Context indices from the number of the clip to generate."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare one clip number and the corresponding Save and Load indices."""
        return io.Schema(
            node_id=MOTION_CLIP_INDEX_ID,
            display_name="MiniMax H3 Motion Context Clip Index",
            category="Arisu Nodes/MiniMax H3",
            description="Set the current clip number once. Save Latent writes this clip and Load Latent reads the previous clip.",
            inputs=[
                io.Int.Input(
                    "clip_number",
                    default=1,
                    min=1,
                    max=MAX_MOTION_CLIP,
                    step=1,
                    socketless=True,
                    tooltip="The clip to generate. Start at 1 to load no previous clip.",
                ),
            ],
            outputs=[
                io.Int.Output("save_index", tooltip="Connect to clip_index on H3 Motion Context Save Latent."),
                io.Int.Output("load_index", tooltip="Connect to clip_index on H3 Motion Context Load Latent. Clip 1 sends 0."),
            ],
        )

    @classmethod
    def execute(cls, clip_number: int) -> io.NodeOutput:
        """Return the current and previous clip indices for Save Latent and Load Latent."""
        return io.NodeOutput(*motion_clip_indices(clip_number))


def _resource_roots() -> Dict[str, str]:
    return image_roots(folder_paths.get_input_directory(), folder_paths.get_output_directory())


def _consume_resources(
    resources: ResourceBundle, length: int, first: Any, last: Any, images: Any, videos: Any, soundtracks: Any, audios: Any, audio_vae: Any
) -> Tuple[Any, ...]:
    validate_bundle(resources)
    if (
        first is not None
        or last is not None
        or any(value is not None for group in (images, videos, soundtracks, audios) for value in (group or {}).values())
    ):
        raise ValueError("resources cannot be combined with individual resource inputs")
    roots = _resource_roots()
    # Validate the entire bundle before decoding or calling any model encoder.
    if len(resources.images) > 9 or len(resources.videos) > 3 or len(resources.audios) > 3:
        raise ValueError("resources exceed active reference capacities")
    for item in resources.sources():
        if item.muted or not item.revision:
            raise ValueError("invalid active resource descriptor")
        validate_source(roots, item)
    if resources.audios or any(item.include_audio for item in resources.videos):
        _require_audio_vae(audio_vae)
    first = torch.from_numpy(read_image(roots, resources.first)) if resources.first else None
    last = torch.from_numpy(read_image(roots, resources.last)) if resources.last else None
    images = {f"ref_image_{i}": torch.from_numpy(read_image(roots, item)) for i, item in enumerate(resources.images)}
    videos, soundtracks = {}, {}
    for i, item in enumerate(resources.videos):
        frames, audio = read_video(roots, item, temporal_shape(length)[0])
        videos[f"ref_video_{i}"] = torch.from_numpy(frames)
        if audio is not None:
            soundtracks[f"ref_video_audio_{i}"] = {"waveform": torch.from_numpy(audio[0]), "sample_rate": audio[1]}
    audios = {}
    for i, item in enumerate(resources.audios):
        waveform, rate = read_audio(roots, item)
        audios[f"ref_audio_{i}"] = {"waveform": torch.from_numpy(waveform), "sample_rate": rate}
    return first, last, images, videos, soundtracks, audios


class ArisuMiniMaxH3ResourceStudio(io.ComfyNode):
    """Prepare immutable source descriptions for the MiniMax H3 Hybrid nodes."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare native controls and a hidden, socketless editing-state widget."""
        return io.Schema(
            node_id="ArisuMiniMaxH3ResourceStudio",
            display_name="MiniMax H3 Resource Studio",
            category="Arisu Nodes/MiniMax H3",
            inputs=[
                io.Combo.Input("aspect_ratio", options=list(ASPECT_RATIO_LABELS), default="16:9 (Widescreen)"),
                io.Boolean.Input(
                    "advertise_resources",
                    default=False,
                    tooltip=(
                        "Hand this bundle to every MiniMax H3 Hybrid to Video node in the root graph without a link; "
                        "their resources socket greys out. Off by default. Read by the frontend."
                    ),
                ),
                io.String.Input("resources_json", default=EMPTY_RESOURCES, socketless=True),
            ],
            outputs=[io.Custom("ARISU_MINIMAX_H3_RESOURCES").Output("resources")],
        )

    @classmethod
    def execute(cls, aspect_ratio: str, advertise_resources: bool, resources_json: str) -> io.NodeOutput:
        """Validate active originals and emit a description bundle, without resizing."""
        if aspect_ratio not in ASPECT_RATIO_LABELS:
            raise ValueError("unknown aspect_ratio")
        bundle = build_bundle(_resource_roots(), resources_json, aspect_ratio)
        feedback = {
            "state": resources_json,
            "aspect_ratio": aspect_ratio,
            "keyframes": {key: asdict(item) if item else None for key, item in (("first", bundle.first), ("last", bundle.last))},
        }
        return io.NodeOutput(bundle, ui={"arisu_resources": [feedback]})

    @classmethod
    def validate_inputs(cls, resources_json: Optional[str] = None) -> Union[bool, str]:
        """Reject malformed persisted state before executing the workflow."""
        try:
            if resources_json is not None:
                parse_resources(resources_json)
            return True
        except (TypeError, ValueError):
            return "invalid resource state; reselect resources"

    @classmethod
    def fingerprint_inputs(cls, resources_json: str, aspect_ratio: Optional[str] = None, **kwargs: Any) -> str:
        """Invalidate output when an active original changes on disk."""
        return source_fingerprint(_resource_roots(), resources_json, aspect_ratio)


class ArisuMiniMaxH3DirectorWorkbench(io.ComfyNode):
    """Emit the finalized current segment for a dedicated long-video workflow."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Declare the film document and the three inputs it supplies to Hybrid."""
        return io.Schema(
            node_id="ArisuMiniMaxH3DirectorWorkbench",
            display_name="MiniMax H3 Director Workbench",
            category="Arisu Nodes/MiniMax H3",
            inputs=[io.String.Input("film_json", default=EMPTY_FILM, socketless=True)],
            outputs=[
                io.String.Output("prompt"),
                _settings_bundle_output(),
                io.Custom("ARISU_MINIMAX_H3_RESOURCES").Output("resources"),
            ],
        )

    @classmethod
    def execute(cls, film_json: str) -> io.NodeOutput:
        """Resolve the selected finalized segment from the current authorized roots."""
        return io.NodeOutput(*render_outputs(film_json, _resource_roots()))

    @classmethod
    def validate_inputs(cls, film_json: Optional[str] = None) -> Union[bool, str]:
        """Reject invalid selected segments before downstream work begins."""
        try:
            if film_json is not None:
                segment_snapshot(parse_document(film_json))
            return True
        except (TypeError, ValueError) as error:
            return str(error)

    @classmethod
    def fingerprint_inputs(cls, film_json: str, **kwargs: Any) -> str:
        """Invalidate the render cache when a bound original changes."""
        return render_fingerprint(film_json, _resource_roots())


def _prepare_workbench_motion(owner: Workbench, job: Generation, context_latent: Dict[str, Any], vae: Optional[comfy.sd.VAE]):
    """Validate and decode the selected tail before committing its observations to the cache."""
    if vae is None:
        raise MotionFootageError("connect a video VAE for motion context")
    samples = context_latent.get("samples") if isinstance(context_latent, dict) else None
    if isinstance(samples, comfy.nested_tensor.NestedTensor):
        samples = samples.unbind()
    if not isinstance(samples, (list, tuple)) or not samples:
        raise MotionFootageError("expected H3 Motion Context Load Latent output")
    video = samples[0]
    if not isinstance(video, torch.Tensor) or video.ndim not in (4, 5):
        raise MotionFootageError("invalid H3 context video tensor")
    if video.ndim == 4:
        video = video.unsqueeze(0)
    if video.shape[0] != 1:
        raise MotionFootageError("motion context requires one video")
    previous_head = 0
    if job.cpu_context:
        from .workbench_execution import motion_metadata, vae_identity

        job.previous_prompt, previous_head = motion_metadata(job)
        if vae_identity(job) != job.vae_revision:
            raise PreparationError("video VAE changed during preparation; generate again")
    start, frame_count, indices = motion_tail(video.shape[2], job.options["context_length"], previous_head)
    tail = video[:, :, start : start + video_latent_t(frame_count)].detach().cpu().contiguous()
    if not all(tail.shape) or not torch.isfinite(tail).all():
        raise MotionFootageError("motion context contains empty dimensions or non-finite values")
    digest = hashlib.sha256(tail.detach().float().cpu().contiguous().numpy().tobytes()).hexdigest()
    key = motion_key(job, tail.shape, job.vae_revision + digest, indices)
    if not owner.cache_motion(job, key):
        if job.cancelled.is_set():
            raise PreparationError("generation cancelled")
        try:
            decoded = vae.decode(tail)
        except (RuntimeError, ValueError, TypeError) as error:
            if comfy.model_management.is_oom(error):
                raise
            raise MotionFootageError("video VAE could not decode the motion tail") from error
        finally:
            if job.cpu_context and vae_identity(job) != job.vae_revision:
                raise PreparationError("video VAE changed during decoding; generate again")
        if not isinstance(decoded, torch.Tensor):
            raise MotionFootageError("video VAE returned an unexpected motion shape")
        if decoded.ndim == 5 and decoded.shape[0] == 1:
            decoded = decoded[0]
        if decoded.ndim != 4 or decoded.shape[0] != frame_count or decoded.shape[-1] != 3 or not all(decoded.shape):
            raise MotionFootageError("video VAE returned an unexpected motion shape")
        decoded = decoded.detach().cpu()
        observations = decoded[indices].float()
        if not torch.isfinite(observations).all():
            raise MotionFootageError("video VAE returned non-finite motion pixels")
        images = (observations.clamp(0, 1).numpy() * 255).round().astype("uint8")
        owner.cache_motion(job, key, [Image.fromarray(image) for image in images])


class ArisuMiniMaxH3PromptWorkbench(io.ComfyNode):
    """Editable text on normal runs; explicitly authorized preparation on button clicks."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        """Expose native bundle sockets and persisted socketless editing controls."""
        return io.Schema(
            node_id="ArisuMiniMaxH3PromptWorkbench",
            display_name="MiniMax H3 Prompt Workbench",
            category="Arisu Nodes/MiniMax H3",
            is_output_node=True,
            hidden=[io.Hidden.unique_id],
            inputs=[
                io.Custom("ARISU_MINIMAX_H3_VIDEO_SETTINGS").Input("video_settings", optional=True, lazy=True),
                io.Custom("ARISU_MINIMAX_H3_RESOURCES").Input("resources", optional=True, lazy=True),
                io.Latent.Input("context_latent", optional=True, lazy=True),
                io.Vae.Input("vae", optional=True, lazy=True),
                io.Combo.Input("agent", options=["codex", "grok", "api", "native"], default="codex", socketless=True),
                io.String.Input("skill", default="bundled:with-ref", socketless=True),
                io.Combo.Input("context_length", options=list(MOTION_WINDOWS), default="22", socketless=True),
                io.Int.Input("audio_context_length", default=24, min=0, max=240, socketless=True),
                io.String.Input("reference_notes", default="{}", socketless=True),
                io.String.Input("trigger_words", default="", socketless=True),
                io.String.Input("requirements", default="", multiline=True, socketless=True),
                io.String.Input("finalized_prompt", default="", multiline=True, socketless=True),
                io.String.Input("prepare_job", default="", optional=True, socketless=True),
                io.Boolean.Input("motion_enabled", default=True, optional=True, socketless=True),
                io.String.Input("selection_id", default="", optional=True, socketless=True),
            ],
            outputs=[io.String.Output("prompt")],
        )

    @classmethod
    def check_lazy_status(cls, prepare_job: str = "", context_latent: Optional[Dict[str, Any]] = None, **kwargs: Any) -> List[str]:
        """A normal string run never evaluates generation inputs, including the VAE."""
        if not prepare_job:
            return []
        job = workbench_service().preparation(prepare_job, getattr(cls.hidden, "unique_id", None))
        inputs = job.graph[job.node_id]["inputs"]
        needed = [name for name in ("video_settings", "resources", "context_latent") if name in inputs]
        if context_latent is not None and "vae" in inputs:
            needed.append("vae")
        return needed

    @classmethod
    def execute(
        cls,
        agent: str,
        skill: str,
        context_length: str,
        audio_context_length: int,
        reference_notes: str,
        trigger_words: str,
        requirements: str,
        finalized_prompt: str,
        video_settings: Optional[VideoSettings] = None,
        resources: Optional[ResourceBundle] = None,
        context_latent: Optional[Dict[str, Any]] = None,
        vae: Optional[comfy.sd.VAE] = None,
        prepare_job: str = "",
        motion_enabled: bool = True,
        selection_id: str = "",
    ) -> io.NodeOutput:
        """Return finalized text; an authorized queue request may prepare context only."""
        if agent == "native" and workbench_execution.run_native(getattr(cls.hidden, "unique_id", None)):
            return io.NodeOutput("")
        if not prepare_job:
            return io.NodeOutput(finalized_prompt)
        owner = workbench_service()
        job = owner.take(prepare_job, getattr(cls.hidden, "unique_id", None))
        try:
            if not job.cpu_context:
                job.settings, job.resources, job.roots = video_settings, resources, _resource_roots()
            if context_latent is not None:
                _prepare_workbench_motion(owner, job, context_latent, vae)
            owner.enforce_budget()
        except comfy.model_management.InterruptProcessingException:
            job.cancelled.set()
            raise
        except Exception as error:
            job.error = (
                str(error)
                if isinstance(error, PreparationError)
                else "Motion or resource preparation failed; check inputs and server logs."
            )
            raise
        finally:
            job.preparation_done.set()
            job.prepared.set()
        return io.NodeOutput(finalized_prompt)


class ArisuMiniMaxH3SelfLiftProgressiveSampler(io.ComfyNode):
    """Run the SelfLift H3 low-resolution prefix, resolution transition, and full-resolution suffix."""

    @classmethod
    def define_schema(cls) -> io.Schema:
        upscalers = list_upscaler_models()
        return io.Schema(
            node_id="ArisuMiniMaxH3SelfLiftProgressiveSampler",
            display_name="MiniMax H3 SelfLift Progressive Sampler",
            category="Arisu Nodes/MiniMax H3",
            description="Run early Euler steps at low resolution, lift the video latent, and finish at the target size while continuing the audio.",
            inputs=[
                io.Model.Input("model"),
                io.Model.Input(
                    "model_hires", optional=True, tooltip="Optional high-resolution model with the same architecture and latent format."
                ),
                io.Conditioning.Input("conditioning"),
                io.Vae.Input("vae", tooltip="H3 video VAE for low-resolution guides and optional pixel-anchor correction."),
                io.Latent.Input(
                    "latent_image",
                    display_name="latent",
                    tooltip="Target-resolution H3 latent, including any video and audio masks. For masked hold, use Motion Context's latent output.",
                ),
                io.Latent.Input(
                    "context_latent",
                    optional=True,
                    lazy=True,
                    tooltip="Optional previous latent for decoding the overlap in context and matching a finished masked continuation to the first Geiru-dropped step.",
                ),
                io.Int.Input(
                    "trim_frames",
                    default=0,
                    min=0,
                    optional=True,
                    force_input=True,
                    tooltip="Optional overlap length for recognizing pinned or masked Motion Context frames. Connect the same output to Trim for the delivered clip.",
                ),
                io.Sampler.Input("sampler", tooltip="Use the standard Euler sampler with s_churn=0."),
                io.Sigmas.Input("sigmas"),
                io.Int.Input("seed", default=0, min=0, max=0xFFFFFFFFFFFFFFFF, control_after_generate=True),
                io.Float.Input(
                    "lowres_scale", default=0.5, min=0.25, max=1.0, step=0.05, tooltip="Spatial scale of the low-resolution steps."
                ),
                io.Int.Input(
                    "transition_step",
                    default=6,
                    min=1,
                    max=10000,
                    tooltip="Number of low-resolution steps. Leave at least one full-resolution step.",
                ),
                io.Float.Input(
                    "rho",
                    default=0.0,
                    min=0.0,
                    max=1.0,
                    step=0.05,
                    tooltip="Fraction of highest-risk locations to correct toward the pixel anchor. Zero requires an external upscaler.",
                ),
                io.Float.Input(
                    "w_min", default=0.5, min=0.0, max=1.0, step=0.05, tooltip="Minimum correction strength at selected locations."
                ),
                io.Float.Input(
                    "w_max", default=1.0, min=0.0, max=1.0, step=0.05, tooltip="Maximum correction strength at selected locations."
                ),
                io.Combo.Input(
                    "upscaler_model",
                    options=["none", *upscalers],
                    default=next((name for name in upscalers if "h3" in name.lower()), "none"),
                    tooltip="H3 checkpoint from models/latent_upscale_models. Choose none with rho > 0 for SelfLift-zero.",
                ),
                io.Boolean.Input(
                    "upscaler_unload", default=True, optional=True, tooltip="Unload the learned upscaler from VRAM after the lift."
                ),
                io.Boolean.Input(
                    "highres_tiling",
                    default=False,
                    optional=True,
                    tooltip=(
                        "Experimental. Off by default. Selects 1–8 tiles based on available memory. "
                        "Using multiple tiles can change the final video even with the same seed. "
                        "Audio can also change throughout the clip because each tile predicts sound from a different part of the picture."
                    ),
                ),
            ],
            outputs=[io.Latent.Output("latent")],
        )

    @classmethod
    def check_lazy_status(cls, trim_frames: int = 0, lowres_scale: float = 0.5, **inputs: Any) -> List[str]:
        """Request history for low-resolution guides or a finished masked continuation."""
        if "context_latent" not in inputs or inputs["context_latent"] is not None:
            return []
        if (trim_frames and lowres_scale != 1.0 and has_pinned_head(inputs["conditioning"], trim_frames)) or masked_motion_prefix(
            inputs.get("latent_image", {}),
            trim_frames,
            lowres_scale,
            inputs.get("vae"),
            match_join=finishes_denoising(inputs.get("sigmas")),
        ) is not None:
            return ["context_latent"]
        return []

    @classmethod
    def execute(
        cls,
        model: io.Model.Type,
        conditioning: io.Conditioning.Type,
        vae: io.Vae.Type,
        latent_image: io.Latent.Type,
        sampler: io.Sampler.Type,
        sigmas: torch.Tensor,
        seed: int,
        transition_step: int,
        lowres_scale: float,
        rho: float,
        w_min: float,
        w_max: float,
        upscaler_model: str,
        model_hires: Optional[io.Model.Type] = None,
        highres_tiling: bool = False,
        upscaler_unload: bool = True,
        context_latent: Optional[io.Latent.Type] = None,
        trim_frames: int = 0,
    ) -> io.NodeOutput:
        """Sample one target-resolution latent using the selected direct lift and correction."""
        if rho == 0.0 and upscaler_model == "none":
            raise ValueError("SelfLift H3: choose rho > 0 for SelfLift-zero or select an external H3 upscaler.")
        lifter = None
        if upscaler_model != "none":
            if rho > 0.0 and w_max > 0.0:
                _LOGGER.warning("SelfLift H3: using an external upscaler with pixel-anchor correction is experimental.")
            lifter = partial(learned_latent_lift, model_name=upscaler_model, force_unload=upscaler_unload)
        return io.NodeOutput(
            progressive_sample(
                model,
                conditioning,
                vae,
                latent_image,
                sampler,
                sigmas,
                seed,
                transition_step,
                lowres_scale,
                rho,
                w_min,
                w_max,
                "nearest",
                latent_lifter=lifter,
                highres_tiling=highres_tiling,
                model_hires=model_hires,
                context_latent=context_latent,
                trim_frames=trim_frames,
            )
        )


NODES: List[Type[io.ComfyNode]] = [
    ArisuMiniMaxH3ModelLoader,
    ArisuMiniMaxH3PromptWorkbench,
    ArisuMiniMaxH3DirectorWorkbench,
    ArisuMiniMaxH3ResourceStudio,
    ArisuMiniMaxH3HybridToVideo,
    ArisuMiniMaxH3HybridToVideoAdvanced,
    ArisuMiniMaxH3VideoSettings,
    ArisuMiniMaxH3VideoSettingsUpscale,
    ArisuMiniMaxH3UnpackVideoSettings,
    ArisuMiniMaxH3MotionContextClipIndex,
    ArisuMiniMaxH3SelfLiftProgressiveSampler,
]
