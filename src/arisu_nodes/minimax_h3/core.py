"""ComfyUI-free logic for the MiniMax H3 node family.

Everything here imports only the standard library so it can be unit-tested in
the project's own environment, without torch or ComfyUI on the path. The
numbers mirror ComfyUI's ``comfy_extras/nodes_minimax_h3.py`` (v0.34.5): the
17k+5 frame grid at 24 fps, the 40 Hz audio latent grid, the 32-pixel canvas
multiple, and the reference sizing rules.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
import mimetypes
import operator
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, TypeVar, Union

from ..common.core import image_content_type, relative_path

T = TypeVar("T")

# Loader descriptors contain only immutable header data, never tensors/readers.
H3_HEADER_LIMIT = 16 * 1024 * 1024
H3_WEIGHT_DTYPES = ("default", "fp8_e4m3fn", "fp8_e4m3fn_fast", "fp8_e5m2")
_TENSOR_BYTES = {
    "BOOL": 1,
    "U8": 1,
    "I8": 1,
    "I16": 2,
    "U16": 2,
    "F16": 2,
    "BF16": 2,
    "I32": 4,
    "U32": 4,
    "F32": 4,
    "I64": 8,
    "U64": 8,
    "F64": 8,
    "F8_E4M3": 1,
    "F8_E5M2": 1,
    "F8_E8M0": 1,
}


@dataclass(frozen=True)
class H3Tensor:
    """One validated safetensors header entry; offsets are relative to data."""

    name: str
    dtype: str
    shape: Tuple[int, ...]
    start: int
    end: int


@dataclass(frozen=True)
class H3Source:
    """A bounded checkpoint snapshot used to refuse changed-source reloads."""

    path: str
    identity: Tuple[int, ...]
    digest: str
    data_start: int
    tensors: Tuple[H3Tensor, ...]
    metadata: Tuple[Tuple[str, str], ...]
    representation: str
    architecture: str


@dataclass(frozen=True)
class H3Plan:
    """Reproducible raw replacement recipe with no retained model state."""

    base: H3Source
    overlay: H3Source
    families: Tuple[Tuple[str, ...], ...]
    block_start: int
    block_end: int
    include_final: bool
    weight_dtype: str
    overlay_bytes: int
    fingerprint: str
    revision: str = "raw_adaln_v1"


def h3_json(text: Union[str, bytes]) -> Any:
    """Parse bounded checkpoint JSON without duplicate keys or nonfinite numbers."""

    def pairs(items: List[Tuple[str, Any]]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate checkpoint JSON key: {key}")
            result[key] = value
        return result

    def constant(value: str) -> Any:
        raise ValueError(f"nonfinite checkpoint JSON value: {value}")

    def number(value: str) -> float:
        result = float(value)
        if not math.isfinite(result):
            constant(value)
        return result

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_constant=constant, parse_float=number)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("malformed checkpoint JSON") from exc


def h3_header(raw: bytes, data_size: int) -> Tuple[Tuple[H3Tensor, ...], Tuple[Tuple[str, str], ...]]:
    """Validate safetensors structure before asking the official reader for tensors."""
    if not 0 < len(raw) <= H3_HEADER_LIMIT:
        raise ValueError("checkpoint header exceeds the 16 MiB limit or is empty")
    header = h3_json(raw)
    if not isinstance(header, dict):
        raise ValueError("checkpoint header must be an object")  # noqa: TRY004 -- malformed file content, not a caller type error.
    metadata = header.pop("__metadata__", {})
    if not isinstance(metadata, dict) or any(not isinstance(v, str) for v in metadata.values()):
        raise ValueError("checkpoint metadata must contain strings")
    entries = []
    for name, value in header.items():
        if not name or not isinstance(value, dict) or set(value) != {"dtype", "shape", "data_offsets"}:
            raise ValueError(f"invalid tensor descriptor: {name}")
        dtype, shape, offsets = value["dtype"], value["shape"], value["data_offsets"]
        if not isinstance(dtype, str) or dtype not in _TENSOR_BYTES:
            raise ValueError(f"unsupported tensor dtype: {name}")
        if not isinstance(shape, list) or len(shape) > 16 or any(type(d) is not int or d < 0 or d > 2**63 - 1 for d in shape):
            raise ValueError(f"invalid tensor shape: {name}")
        if not isinstance(offsets, list) or len(offsets) != 2 or any(type(v) is not int for v in offsets):
            raise ValueError(f"invalid tensor offsets: {name}")
        start, end = offsets
        if not 0 <= start <= end <= data_size or end - start != math.prod(shape) * _TENSOR_BYTES[dtype]:
            raise ValueError(f"invalid tensor byte range: {name}")
        entries.append(H3Tensor(name, dtype, tuple(shape), start, end))
    cursor = 0
    for entry in sorted(entries, key=lambda item: (item.start, item.end)):
        if entry.start != cursor:
            raise ValueError(f"overlapping or incomplete tensor data: {entry.name}")
        cursor = entry.end
    if not entries or cursor != data_size:
        raise ValueError("truncated or unindexed checkpoint data")
    return tuple(sorted(entries, key=lambda item: item.name)), tuple(sorted(metadata.items()))


def h3_architecture(tensors: Tuple[H3Tensor, ...], metadata: Tuple[Tuple[str, str], ...]) -> Tuple[str, str]:
    """Recognize unprefixed H3 and resolve shape-derived and effective configuration."""
    entries = {t.name: t for t in tensors}
    metadata_values = dict(metadata)
    if "_quantization_metadata" in metadata_values:
        quantization = h3_json(metadata_values["_quantization_metadata"])
        if not isinstance(quantization, dict) or not isinstance(quantization.get("layers"), dict):
            raise ValueError("invalid H3 quantization metadata layers")
        for layer, declaration in quantization["layers"].items():
            if not isinstance(declaration, dict) or not isinstance(declaration.get("format"), str):
                raise ValueError(f"invalid H3 quantization declaration: {layer}")  # noqa: TRY004 -- malformed serialized metadata.

    def shape(name: str, rank: int) -> Tuple[int, ...]:
        entry = entries.get(name)
        if entry is None or len(entry.shape) != rank or any(d <= 0 for d in entry.shape):
            raise ValueError(f"unsupported H3 layout (unprefixed tensors required): {name}")
        return entry.shape

    hidden, video = shape("video_patch_proj.weight", 2)
    audio_hidden, audio = shape("audio_patch_proj.weight", 2)
    out_video, out_hidden = shape("final_layer.video_out.weight", 2)
    out_audio, out_audio_hidden = shape("final_layer.audio_out.weight", 2)
    if (
        hidden != audio_hidden
        or hidden != out_hidden
        or hidden != out_audio_hidden
        or video != out_video
        or audio != out_audio
        or video % 4
    ):
        raise ValueError("inconsistent H3 input/output dimensions")
    blocks = {int(m.group(1)) for k in entries if (m := re.match(r"^blocks\.(\d+)\.", k))}
    refiners = {int(m.group(1)) for k in entries if (m := re.match(r"^token_refiner\.blocks\.(\d+)\.", k))}
    if blocks != set(range(50)) or refiners != {0, 1}:
        raise ValueError("unsupported H3 topology: expected 50 blocks and two token refiner blocks")
    head_dim = shape("blocks.0.attn.q_norm.weight", 1)[0]
    qkv = shape("blocks.0.attn.qkv_proj.weight", 2)
    ffn = shape("blocks.0.mlp.fc1.weight", 2)
    if qkv[0] % (3 * head_dim) or qkv[1] != hidden or ffn[0] % 2 or ffn[1] != hidden:
        raise ValueError("inconsistent H3 attention/MLP dimensions")
    required = {
        "video_patch_proj.bias": (hidden,),
        "audio_patch_proj.bias": (hidden,),
        "condition_proj.bias": (hidden,),
        "final_layer.video_out.bias": (video,),
        "final_layer.audio_out.bias": (audio,),
        "final_layer.norm.weight": (hidden,),
        "token_refiner.final_norm.weight": (hidden,),
    }
    for prefix in [f"blocks.{i}" for i in range(50)] + [f"token_refiner.blocks.{i}" for i in range(2)]:
        for suffix, dims in {
            "attn.q_norm.weight": (head_dim,),
            "attn.k_norm.weight": (head_dim,),
            "attn.qkv_proj.weight": qkv,
            "attn.out_proj.weight": (hidden, qkv[0] // 3),
            "mlp.fc1.weight": ffn,
            "mlp.fc2.weight": (hidden, ffn[0] // 2),
            "norm1.weight": (hidden,),
            "norm2.weight": (hidden,),
        }.items():
            required[f"{prefix}.{suffix}"] = dims
    for key, dims in required.items():
        if shape(key, len(dims)) != dims:
            raise ValueError(f"inconsistent H3 architecture: {key}")
    derived = {
        "image_model": "minimax_h3",
        "hidden_size": hidden,
        "num_layers": 50,
        "token_refiner_num_layers": 2,
        "latents_dim": video // 4,
        "audio_latents_dim": audio,
        "attention_head_dim": head_dim,
        "num_attention_heads": qkv[0] // (3 * head_dim),
        "ffn_hidden_size": ffn[0] // 2,
        "text_dim": shape("condition_proj.weight", 2)[1],
        "rope_inv_freq_len": shape("rope.inv_freq", 1)[0],
        "gate_compress": "blocks.0.attn.to_gate_compress.weight" in entries,
    }
    if "adaln_t_table" in entries:
        if (
            shape("adaln_t_table", 2) != (1025, 8)
            or entries["adaln_t_table"].dtype != "F32"
            or any(k.startswith("time_embedder.") for k in entries)
        ):
            raise ValueError("unsupported pruned H3 curve representation: expected finite F32 [1025, 8] without time embedder")
        representation, width = "pruned", 8
        derived.update(adaln_curve_grid=1025, time_embed_dim=8)
    else:
        representation = "full"
        time_hidden, time_input = shape("time_embedder.proj_in.weight", 2)
        width, time_out_hidden = shape("time_embedder.proj_out.weight", 2)
        if time_hidden != time_out_hidden:
            raise ValueError("inconsistent H3 time embedder")
        if shape("time_embedder.proj_in.bias", 1) != (time_hidden,) or shape("time_embedder.proj_out.bias", 1) != (width,):
            raise ValueError("inconsistent H3 time embedder bias")
        derived.update(timestep_input_dim=time_input, time_embed_hidden_size=time_hidden, time_embed_dim=width)
    for index in range(50):
        prefix = f"blocks.{index}.adaln_proj.linear"
        if shape(prefix + ".weight", 2) != (hidden * 18, width) or shape(prefix + ".bias", 1) != (hidden * 18,):
            raise ValueError(f"inconsistent H3 AdaLN dimensions: {prefix}")
    if shape("final_layer.adaln_proj.linear.weight", 2) != (hidden * 2, width) or shape("final_layer.adaln_proj.linear.bias", 1) != (
        hidden * 2,
    ):
        raise ValueError("inconsistent H3 final AdaLN dimensions")
    config = h3_json(dict(metadata).get("config", "{}"))
    if not isinstance(config, dict) or not isinstance(config.get("transformer", {}), dict):
        raise ValueError("invalid H3 config.transformer metadata")  # noqa: TRY004 -- malformed serialized metadata.
    transformer = config.get("transformer", {})
    for key, value in derived.items():
        if key in transformer and (type(transformer[key]) is not type(value) or transformer[key] != value):
            raise ValueError(f"H3 architecture metadata conflicts with tensors: {key}")
    effective = {
        "patch_size": [1, 2, 2],
        "norm_eps": 1e-5,
        "qk_norm_eps": 1e-5,
        "final_norm_eps": 1e-5,
        "sigma_shift_video": 12.0,
        "sigma_shift_audio": 3.0,
        "adaln_curve_grid": None,
        "adaln_out_features": hidden * 18,
        "final_adaln_out_features": hidden * 2,
        **derived,
        **transformer,
    }
    if shape("condition_proj.weight", 2)[0] != hidden:
        raise ValueError("inconsistent H3 text projection")
    for key in ("norm_eps", "qk_norm_eps", "final_norm_eps", "sigma_shift_video", "sigma_shift_audio"):
        if type(effective[key]) not in (int, float) or not math.isfinite(effective[key]) or effective[key] <= 0:
            raise ValueError(f"unsupported H3 configuration: {key}")
    if (
        effective["patch_size"] != [1, 2, 2]
        or effective["adaln_out_features"] != hidden * 18
        or effective["final_adaln_out_features"] != hidden * 2
    ):
        raise ValueError("unsupported H3 patch/AdaLN configuration")
    if representation == "full" and transformer.get("adaln_curve_grid") is not None:
        raise ValueError("full H3 cannot declare a pruned curve representation")
    # Include the complete structural signature: extra heads/gates are behavior, not descriptive metadata.
    signature = {"config": effective, "shapes": [(t.name, t.shape) for t in tensors if not t.name.endswith(".comfy_quant")]}
    return representation, json.dumps(signature, sort_keys=True, separators=(",", ":"), allow_nan=False)


def h3_selection(mode: Any, weight_dtype: str) -> Tuple[str, int, int, bool]:
    """Validate only the active branch before resolving any checkpoint names."""
    if weight_dtype not in H3_WEIGHT_DTYPES:
        raise ValueError("unsupported weight_dtype")
    if not isinstance(mode, dict) or mode.get("mode") not in ("native", "hybrid"):
        raise ValueError("mode must be native or hybrid")
    if mode["mode"] == "native":
        return "native", 0, 0, False
    start, end, final = mode.get("block_start"), mode.get("block_end"), mode.get("include_final_adaln")
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= 49:
        raise ValueError("hybrid block range must be integers satisfying 0 <= block_start <= block_end <= 49 (inclusive)")
    if type(final) is not bool:
        raise ValueError("include_final_adaln must be a boolean")
    return "hybrid", start, end, final


def h3_plan(base: H3Source, overlay: H3Source, start: int, end: int, final: bool, weight_dtype: str) -> H3Plan:
    """Plan complete-family replacement for matching, unquantized H3 layouts."""
    h3_selection({"mode": "hybrid", "block_start": start, "block_end": end, "include_final_adaln": final}, weight_dtype)
    for role, source in (("base", base), ("overlay", overlay)):
        metadata = dict(source.metadata)
        if metadata.get("minimax_h3_delta") == "baked" or any(k.startswith("h3_delta_") for k in metadata):
            raise ValueError(f"{role}: declared pre-composed H3 is supported in native only")
        # No quantized hybrid interpretation has been qualified. Refuse both header
        # declarations and tensor companions rather than allowing native conversion
        # to silently overwrite a transplanted declaration.
        if "_quantization_metadata" in metadata or any(
            t.dtype not in ("F16", "BF16", "F32")
            or t.name.endswith(
                (".comfy_quant", "scaled_fp8", "weight_scale", "input_scale", "weight_scale_2", "scale_weight", "scale_input")
            )
            for t in source.tensors
        ):
            raise ValueError(f"{role}: quantized hybrid representations are not yet supported; use native")
        config = h3_json(source.architecture)["config"]
        allowed_config = {
            "image_model",
            "hidden_size",
            "num_layers",
            "token_refiner_num_layers",
            "latents_dim",
            "audio_latents_dim",
            "attention_head_dim",
            "num_attention_heads",
            "ffn_hidden_size",
            "text_dim",
            "rope_inv_freq_len",
            "gate_compress",
            "adaln_curve_grid",
            "time_embed_dim",
            "timestep_input_dim",
            "time_embed_hidden_size",
            "patch_size",
            "norm_eps",
            "qk_norm_eps",
            "final_norm_eps",
            "sigma_shift_video",
            "sigma_shift_audio",
            "adaln_out_features",
            "final_adaln_out_features",
        }
        if set(config) - allowed_config or len(source.tensors) != (532 if source.representation == "pruned" else 535):
            raise ValueError(f"{role}: unsupported hybrid H3 architecture variant or companion tensors")
        canonical = {
            "hidden_size": 5376,
            "num_attention_heads": 56,
            "attention_head_dim": 128,
            "ffn_hidden_size": 14336,
            "text_dim": 5120,
            "latents_dim": 24,
            "audio_latents_dim": 32,
            "patch_size": [1, 2, 2],
            "rope_inv_freq_len": 16,
            "gate_compress": False,
            "time_embed_dim": 8 if source.representation == "pruned" else 2688,
        }
        if source.representation == "full":
            canonical.update(timestep_input_dim=256, time_embed_hidden_size=5376)
        for key, value in canonical.items():
            if config.get(key) != value:
                raise ValueError(f"{role}: unsupported hybrid H3 architecture: {key}")
    if base.representation != overlay.representation or base.architecture != overlay.architecture:
        raise ValueError("base/overlay H3 architecture or full/pruned representation mismatch")
    prefixes = [f"blocks.{i}.adaln_proj.linear" for i in range(start, end + 1)]
    if final:
        prefixes.append("final_layer.adaln_proj.linear")
    base_entries, overlay_entries = ({t.name: t for t in source.tensors} for source in (base, overlay))
    families, byte_count = [], 0
    for prefix in prefixes:
        keys = tuple(sorted(k for k in base_entries if k.startswith(prefix + ".")))
        if set(keys) != {prefix + ".weight", prefix + ".bias"}:
            raise ValueError(f"unsupported or incomplete AdaLN family: {prefix}")
        for key in keys:
            a, b = base_entries[key], overlay_entries[key]
            if a.dtype != b.dtype or a.shape != b.shape:
                raise ValueError(f"selected family shape/dtype mismatch: {key}")
            byte_count += b.end - b.start
        families.append(keys)
    fingerprint = hashlib.sha256(
        repr(
            (
                base.path,
                base.identity,
                base.digest,
                overlay.path,
                overlay.identity,
                overlay.digest,
                start,
                end,
                final,
                weight_dtype,
                "raw_adaln_v1",
            )
        ).encode()
    ).hexdigest()
    return H3Plan(base, overlay, tuple(families), start, end, final, weight_dtype, byte_count, fingerprint)


def media_kind(path: str) -> Optional[str]:
    """Apply the image allowlist, then classify audio/video using standard MIME types."""
    if image_content_type(path):
        return "image"
    mime, _ = mimetypes.guess_type(path, strict=False)
    kind = mime.split("/", 1)[0] if mime else None
    return kind if kind in ("video", "audio") else None


CANVAS_MULTIPLE = 32
BASE_SHORT_EDGE = 768
MAX_PIXELS = 768 * 1344
REF_IMAGE_SHORT_EDGE = 2048
FPS = 24
QWEN_FPS = 2
AUDIO_LATENT_FPS = 40
SPATIAL_DOWNSCALE = 16
VIDEO_LATENT_CHANNELS = 24
AUDIO_LATENT_CHANNELS = 32
AUDIO_CHANNELS = 2
# Valid clip lengths are 17k + 5 pixel frames: 5, 22, 39, ...
MIN_CLIP_FRAMES = 5
CLIP_FRAME_STEP = 17

REF_IMAGE_SIZE_MODES = ("match", "max")
FRAME_TAG_MODES = ("after_refs", "before_refs", "none")
# The labels of ComfyUI's core Resolution Selector node, so workflows read the same.
ASPECT_RATIOS: Tuple[Tuple[str, int, int], ...] = (
    ("1:1 (Square)", 1, 1),
    ("2:3 (Portrait Photo)", 2, 3),
    ("3:2 (Photo)", 3, 2),
    ("3:4 (Portrait Standard)", 3, 4),
    ("4:3 (Standard)", 4, 3),
    ("9:16 (Portrait Widescreen)", 9, 16),
    ("16:9 (Widescreen)", 16, 9),
    ("21:9 (Ultrawide)", 21, 9),
)
ASPECT_RATIO_LABELS: Tuple[str, ...] = tuple(label for label, _w, _h in ASPECT_RATIOS)
# The core node's megapixel: 1024 x 1024 pixels, not 10^6.
MEGAPIXEL = 1024 * 1024


def align_frame_count(n: int) -> int:
    """Snap a frame count up to the model's 17k+5 grid.

    Args:
        n: Requested frame count.

    Returns:
        The smallest count ``>= n`` that is congruent to 5 modulo 17.
    """
    while n % CLIP_FRAME_STEP != MIN_CLIP_FRAMES:
        n += 1
    return n


def video_latent_t(frame_count: int) -> int:
    """Return the video latent length for an aligned pixel frame count.

    The first 5 pixel frames map to 2 latent frames; every further 17 pixel
    frames add 5 latent frames.

    Args:
        frame_count: Pixel frame count on the 17k+5 grid.

    Returns:
        Number of latent frames along the temporal axis.
    """
    if frame_count <= MIN_CLIP_FRAMES:
        return 2
    return ((frame_count - MIN_CLIP_FRAMES) // CLIP_FRAME_STEP) * 5 + 2


def temporal_shape(length: int) -> Tuple[int, int, int]:
    """Resolve a requested length into the model's temporal sizes.

    Args:
        length: Requested frame count at 24 fps; anything below 5 is raised to 5.

    Returns:
        ``(frame_count, video_latent_t, audio_latent_t)``: the aligned pixel
        frame count, the video latent length, and the 40 Hz audio latent length.
    """
    frame_count = align_frame_count(max(MIN_CLIP_FRAMES, length))
    duration = frame_count / FPS
    return frame_count, video_latent_t(frame_count), round(duration * AUDIO_LATENT_FPS)


def round_to_canvas(value: float) -> int:
    """Round a pixel size to the nearest canvas multiple, never below one multiple.

    Args:
        value: Pixel size, possibly fractional.

    Returns:
        ``value`` rounded to a multiple of 32, at least 32.
    """
    return max(CANVAS_MULTIPLE, round(value / CANVAS_MULTIPLE) * CANVAS_MULTIPLE)


def adapt_canvas(width: int, height: int) -> Tuple[int, int]:
    """Fit an aspect ratio onto the 768-short-edge canvas with a 768x1344 area cap.

    Args:
        width: Source width in pixels.
        height: Source height in pixels.

    Returns:
        ``(canvas_width, canvas_height)``, each rounded to a multiple of 32.
    """
    ratio = width / height
    if ratio >= 1.0:
        nom_w, nom_h = BASE_SHORT_EDGE * ratio, float(BASE_SHORT_EDGE)
    else:
        nom_w, nom_h = float(BASE_SHORT_EDGE), BASE_SHORT_EDGE / ratio
    if nom_w * nom_h > MAX_PIXELS:
        s = math.sqrt(MAX_PIXELS / (nom_w * nom_h))
        nom_w, nom_h = nom_w * s, nom_h * s
    return round_to_canvas(nom_w), round_to_canvas(nom_h)


def ref_image_canvas(ref_width: int, ref_height: int, target_width: int, target_height: int, mode: str) -> Tuple[int, int]:
    """Size a reference image for encoding; aspect-preserving and never upscaled.

    Args:
        ref_width: Reference image width in pixels.
        ref_height: Reference image height in pixels.
        target_width: Generation width in pixels.
        target_height: Generation height in pixels.
        mode: ``"match"`` scales down to the generation's pixel area; ``"max"``
            caps the short edge at 2048 px.

    Returns:
        ``(width, height)`` for the encoded reference, multiples of 32.

    Raises:
        ValueError: If ``mode`` is not one of ``REF_IMAGE_SIZE_MODES``.
    """
    if mode == "match":
        scale = min(1.0, math.sqrt((target_width * target_height) / (ref_width * ref_height)))
    elif mode == "max":
        scale = min(1.0, REF_IMAGE_SHORT_EDGE / min(ref_width, ref_height))
    else:
        raise ValueError(f"unknown ref_image_size {mode!r}; expected one of {REF_IMAGE_SIZE_MODES}")
    return round_to_canvas(ref_width * scale), round_to_canvas(ref_height * scale)


def ref_video_canvas(video_width: int, video_height: int) -> Tuple[int, int]:
    """Size a reference video for encoding: the adapted canvas, or smaller if the source is.

    Args:
        video_width: Source frame width in pixels.
        video_height: Source frame height in pixels.

    Returns:
        ``(width, height)`` for the encoded clip, multiples of 32.
    """
    canvas_w, canvas_h = adapt_canvas(video_width, video_height)
    if video_width * video_height < canvas_w * canvas_h:
        return round_to_canvas(video_width), round_to_canvas(video_height)
    return canvas_w, canvas_h


def clip_frames(start: float, end: float) -> int:
    """Count complete H3 video frames in a source interval at the native frame rate."""
    return math.floor((Fraction(str(end)) - Fraction(str(start))) * FPS)


def align_clip_frames(n_frames: int, frame_count: int) -> int:
    """Crop a reference clip length to the target duration and down to the 17k+5 grid.

    Args:
        n_frames: Frames available in the reference clip.
        frame_count: Aligned frame count of the target video.

    Returns:
        The number of leading frames to keep.

    Raises:
        ValueError: If fewer than 5 frames are available.
    """
    n = min(n_frames, frame_count)
    if n < MIN_CLIP_FRAMES:
        raise ValueError("MiniMax H3 reference videos need at least 5 frames (~0.2s at 24 fps)")
    while n % CLIP_FRAME_STEP != MIN_CLIP_FRAMES:
        n -= 1
    return n


def qwen_sample_indices(n_frames: int) -> List[int]:
    """Indices of the frames the text encoder sees: a 2 fps subsample of a 24 fps clip.

    Args:
        n_frames: Frames in the aligned reference clip.

    Returns:
        Frame indices ``0, 12, 24, ...`` below ``n_frames``.
    """
    return list(range(0, n_frames, FPS // QWEN_FPS))


def qwen_timestamps(count: int) -> List[float]:
    """Timestamps in seconds for ``count`` frames sampled at 2 fps.

    Args:
        count: Number of sampled frames.

    Returns:
        ``[0.0, 0.5, 1.0, ...]`` of length ``count``.
    """
    return [i / QWEN_FPS for i in range(count)]


def soundtrack_key(video_slot: str) -> str:
    """Name of the soundtrack slot paired with a reference video slot.

    ``ref_video_audio_N`` belongs to ``ref_video_N``.

    Args:
        video_slot: A reference video slot name such as ``"ref_video_2"``.

    Returns:
        The matching soundtrack slot name, ``"ref_video_audio_2"``.
    """
    return "ref_video_audio_" + video_slot.rsplit("_", 1)[-1]


def order_picture_items(mode: str, frame_items: Sequence[T], ref_items: Sequence[T]) -> List[T]:
    """Order the ``<Picture N>`` items the text encoder sees.

    The tokenizer numbers picture items 1-based in list order, so this decides
    whether first/last frames take ordinals before or after the reference
    images, or stay invisible to the prompt.

    Args:
        mode: One of ``FRAME_TAG_MODES``.
        frame_items: Items for the first/last frames, in that order.
        ref_items: Items for the reference images, in slot order.

    Returns:
        The combined list in presentation order.

    Raises:
        ValueError: If ``mode`` is not one of ``FRAME_TAG_MODES``.
    """
    if mode == "after_refs":
        return [*ref_items, *frame_items]
    if mode == "before_refs":
        return [*frame_items, *ref_items]
    if mode == "none":
        return list(ref_items)
    raise ValueError(f"unknown frame_picture_tags {mode!r}; expected one of {FRAME_TAG_MODES}")


def latent_size(width: int, height: int) -> Tuple[int, int]:
    """Spatial latent size for a pixel canvas.

    Args:
        width: Canvas width in pixels, a multiple of 32.
        height: Canvas height in pixels, a multiple of 32.

    Returns:
        ``(latent_height, latent_width)`` at the 16x spatial downscale.
    """
    return height // SPATIAL_DOWNSCALE, width // SPATIAL_DOWNSCALE


def keyframe_canvases(width: int, height: int, target_width: int, target_height: int) -> List[Tuple[int, int]]:
    """Distinct canvases the keyframes must be encoded at, generation canvas first.

    Args:
        width: Generation width in pixels.
        height: Generation height in pixels.
        target_width: Width of the upscaled video in pixels.
        target_height: Height of the upscaled video in pixels.

    Returns:
        ``[(width, height)]`` when the target equals the generation canvas, else
        ``[(width, height), (target_width, target_height)]``.
    """
    canvases = [(width, height)]
    if (target_width, target_height) != (width, height):
        canvases.append((target_width, target_height))
    return canvases


def frame_needs_resize(frame_shape: Sequence[int], width: int, height: int) -> bool:
    """Whether an image batch has to be resampled to fit a canvas.

    Args:
        frame_shape: Shape of the image batch, ``[B, H, W, C]``.
        width: Canvas width in pixels.
        height: Canvas height in pixels.

    Returns:
        ``True`` when the batch's ``(W, H)`` differ from ``(width, height)``.
    """
    return (frame_shape[2], frame_shape[1]) != (width, height)


def video_frame_count(latent_t: int) -> int:
    """Return the pixel frame count an H3 video latent decodes to.

    The inverse of :func:`video_latent_t`: 2 latent frames decode to 5 pixel
    frames and every further 5 latent frames add 17 pixel frames. Only lengths
    on the 5k+2 grid round-trip through the VAE, so anything else is refused.

    Args:
        latent_t: Number of latent frames along the temporal axis.

    Returns:
        Pixel frame count on the 17k+5 grid.

    Raises:
        ValueError: If ``latent_t`` is not of the form 5k+2 with k >= 0.
    """
    if latent_t < 2 or (latent_t - 2) % 5 != 0:
        raise ValueError(f"an H3 video latent has 5k+2 frames along its temporal axis, got {latent_t}")
    return ((latent_t - 2) // 5) * CLIP_FRAME_STEP + MIN_CLIP_FRAMES


def canvas_from_megapixels(aspect_ratio: str, megapixels: float) -> Tuple[int, int]:
    """Size a canvas from an aspect ratio label and a pixel budget, on the 32-pixel grid.

    Mirrors ComfyUI's core Resolution Selector with ``multiple`` fixed at the
    MiniMax H3 canvas multiple.

    Args:
        aspect_ratio: One of ``ASPECT_RATIO_LABELS``.
        megapixels: Pixel budget in units of 1024 x 1024.

    Returns:
        ``(width, height)`` rounded to multiples of 32, never below 32.

    Raises:
        ValueError: If ``aspect_ratio`` is not one of ``ASPECT_RATIO_LABELS``.
    """
    for label, w_ratio, h_ratio in ASPECT_RATIOS:
        if label == aspect_ratio:
            scale = math.sqrt(megapixels * MEGAPIXEL / (w_ratio * h_ratio))
            return round_to_canvas(w_ratio * scale), round_to_canvas(h_ratio * scale)
    raise ValueError(f"unknown aspect_ratio {aspect_ratio!r}; expected one of {ASPECT_RATIO_LABELS}")


def scaled_canvas(width: int, height: int, factor: float) -> Tuple[int, int]:
    """Scale a canvas by a factor and snap the result to the 32-pixel grid.

    Args:
        width: Canvas width in pixels.
        height: Canvas height in pixels.
        factor: Upscale factor.

    Returns:
        ``(width, height)`` of the scaled canvas, multiples of 32, never below 32.
    """
    return round_to_canvas(width * factor), round_to_canvas(height * factor)


def frames_for_duration(seconds: float) -> int:
    """Frame count for a duration at 24 fps, snapped up to the 17k+5 grid.

    Args:
        seconds: Clip length in seconds.

    Returns:
        The aligned frame count, at least 5; 5.0 s gives 124, the stock default.
    """
    return align_frame_count(max(MIN_CLIP_FRAMES, round(seconds * FPS)))


@dataclass(frozen=True)
class VideoSettings:
    """Everything one settings node derived, for the hybrid nodes' ``video_settings`` input.

    The plain node leaves the target fields ``None``; the Upscale node fills them.
    """

    width: int
    height: int
    length: int
    aspect_ratio: str
    upscale_factor: Optional[float] = None
    target_width: Optional[int] = None
    target_height: Optional[int] = None
    frame_picture_tags: Optional[str] = None


def unpack_video_settings(settings: VideoSettings) -> Tuple[int, int, int, str, float, int, int]:
    """Read scalar settings, using an unchanged canvas when no upscale is defined.

    Args:
        settings: A bundle from Video Settings, Video Settings (Upscale), or Director.

    Returns:
        Width, height, frame count, aspect ratio, upscale factor, target width and
        target height. Missing upscale values become 1.0 and the canvas dimensions.
        The source bundle and its frame count remain unchanged.
    """
    return (
        settings.width,
        settings.height,
        settings.length,
        settings.aspect_ratio,
        settings.upscale_factor if settings.upscale_factor is not None else 1.0,
        settings.target_width if settings.target_width is not None else settings.width,
        settings.target_height if settings.target_height is not None else settings.height,
    )


MOTION_CLIP_INDEX_ID = "ArisuMiniMaxH3MotionContextClipIndex"
MAX_MOTION_CLIP = 9999


def motion_clip_indices(clip_number: int) -> Tuple[int, int]:
    """Return the Save Latent and Load Latent indices for a Motion Context clip.

    Args:
        clip_number: The clip to generate, starting at one.

    Returns:
        The current slot and the preceding slot. Load slot zero starts a new chain.

    Raises:
        ValueError: The clip number is outside the numbered slots of Save Latent.
    """
    if type(clip_number) is not int or not 1 <= clip_number <= MAX_MOTION_CLIP:
        raise ValueError(f"clip_number must be an integer from 1 to {MAX_MOTION_CLIP}")
    return clip_number, clip_number - 1


VIDEO_SETTINGS_IDS = ("ArisuMiniMaxH3VideoSettings", "ArisuMiniMaxH3VideoSettingsUpscale")


def video_settings_outputs(kind: str, inputs: Dict[str, Any]) -> Tuple[Any, ...]:
    """Calculate the CPU settings bundle and its scalar outputs in port order.

    Args:
        kind: A Video Settings node ID.
        inputs: Resolved settings for this node.

    Returns:
        The bundle and all outputs, including the target canvas for Upscale.

    Raises:
        ValueError: A setting is outside its supported range.
    """
    upscale = kind == "ArisuMiniMaxH3VideoSettingsUpscale"
    for name, low, high in (("megapixels", 0.1, 16), ("duration", 0.2, 150), ("upscale_factor", 1, 8)):
        if name == "upscale_factor" and not upscale:
            continue
        number = inputs.get(name)
        if type(number) not in (int, float) or not low <= number <= high:
            raise ValueError("invalid video setting: " + name)
    ratio = inputs.get("aspect_ratio")
    if ratio not in ASPECT_RATIO_LABELS:
        raise ValueError("invalid video setting: aspect_ratio")
    width, height = canvas_from_megapixels(ratio, inputs["megapixels"])
    length = frames_for_duration(inputs["duration"])
    if upscale:
        factor = inputs["upscale_factor"]
        tw, th = scaled_canvas(width, height, factor)
        return (VideoSettings(width, height, length, ratio, factor, tw, th), width, height, length, factor, tw, th, ratio)
    return (VideoSettings(width, height, length, ratio), width, height, length, ratio)


_SCALAR_INPUTS = {
    "PrimitiveInt": ("value", int),
    "PrimitiveFloat": ("value", float),
    "PrimitiveBoolean": ("value", bool),
    "PrimitiveString": ("value", str),
    "PrimitiveNode": ("value", int),
    "INTConstant": ("value", int),
    "JWInteger": ("value", int),
    "easy int": ("value", int),
    "Primitive integer [Crystools]": ("int", int),
}
_ARITHMETIC = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}


def _integer_expression(expression: Any, values: Dict[str, int]) -> int:
    """Read only bounded arithmetic on ComfyMathExpression's named integer inputs."""
    if not isinstance(expression, str) or len(expression) > 256 or not expression.isascii():
        raise ValueError("invalid integer expression")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except (SyntaxError, ValueError):
        raise ValueError("invalid integer expression") from None

    def number(node: ast.AST) -> Union[int, float]:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            result = node.value
        elif isinstance(node, ast.Name) and node.id in values:
            result = values[node.id]
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            operand = number(node.operand)
            result = -operand if isinstance(node.op, ast.USub) else operand
        elif isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
            result = _ARITHMETIC[type(node.op)](number(node.left), number(node.right))
        else:
            raise ValueError("unsupported integer expression")
        if not -(2**63) <= result < 2**63:
            raise ValueError("integer expression out of range")
        return result

    # The INT output truncates once, after the entire expression.
    try:
        return int(number(tree.body))
    except ArithmeticError:
        raise ValueError("invalid integer arithmetic") from None


def resolve_integer(graph: Dict[str, Any], value: Any) -> int:
    """Resolve a literal or a known INT output without executing upstream nodes.

    Args:
        graph: ComfyUI API prompt.
        value: Input literal or [node id, output slot] link.

    Returns:
        The exact integer for the selected output.

    Raises:
        TypeError: A source node has a malformed definition.
        ValueError: The graph cannot be resolved within the supported scalar subset.
    """
    memo: Dict[Tuple[str, int], Any] = {}
    visiting: Set[str] = set()

    def integer(item: Any) -> int:
        result = resolve(item)
        if type(result) is not int or not -(2**63) <= result < 2**63:
            raise ValueError("expected an integer")
        return result

    def resolve(item: Any) -> Any:
        if not isinstance(item, list):
            return item
        if len(item) != 2 or not isinstance(item[0], str) or type(item[1]) is not int or item[1] < 0:
            raise ValueError("invalid integer input")
        key, slot = item
        if (key, slot) in memo:
            return memo[key, slot]
        if key in visiting or len(visiting) + len(memo) >= 64:
            raise ValueError("cyclic or oversized integer graph")
        entry = graph.get(key)
        if not isinstance(entry, dict) or not isinstance(entry.get("inputs"), dict) or not isinstance(entry.get("class_type"), str):
            raise TypeError("invalid integer source")
        kind, inputs = entry["class_type"], entry["inputs"]
        visiting.add(key)
        if kind in _SCALAR_INPUTS and slot == 0:
            name, expected = _SCALAR_INPUTS[kind]
            if inputs.keys() != {name}:
                raise ValueError("invalid scalar inputs")
            result = resolve(inputs[name])
            # JSON serializes whole-number FLOAT widgets without a decimal point.
            if expected is float and type(result) is int and -(2**63) <= result < 2**63:
                result = float(result)
            if type(result) is not expected:
                raise ValueError("invalid scalar type")
        elif kind == "Reroute" and slot == 0 and len(inputs) == 1:
            result = resolve(next(iter(inputs.values())))
        elif kind == MOTION_CLIP_INDEX_ID and slot in (0, 1) and inputs.keys() == {"clip_number"}:
            result = motion_clip_indices(integer(inputs["clip_number"]))[slot]
        elif kind in VIDEO_SETTINGS_IDS:
            fields = {"aspect_ratio", "megapixels", "duration", "advertise_settings"}
            upscale = kind.endswith("Upscale")
            if upscale:
                fields.add("upscale_factor")
            if inputs.keys() != fields or slot not in ((1, 2, 3, 5, 6) if upscale else (1, 2, 3)):
                raise ValueError("invalid video settings inputs or output")
            settings = {name: resolve(v) for name, v in inputs.items()}
            if type(settings["advertise_settings"]) is not bool:
                raise ValueError("invalid video settings switch")
            result = video_settings_outputs(kind, settings)[slot]
        elif kind == "ComfyMathExpression" and slot == 1 and len(inputs) <= 27:
            values = {}
            for name, operand in inputs.items():
                if name == "expression":
                    continue
                if not isinstance(name, str) or not re.fullmatch(r"values\.[a-z]", name):
                    raise ValueError("invalid math input")
                values[name[-1]] = integer(operand)
            result = _integer_expression(inputs.get("expression"), values)
        else:
            raise ValueError("unsupported integer source or output slot")
        visiting.remove(key)
        memo[key, slot] = result
        return result

    return integer(value)


def _motion_load_entry(graph: Dict[str, Any], entry: Dict[str, Any]) -> Dict[str, Any]:
    """Freeze only the loader's index. Preserve every other consumer of the link."""
    inputs = entry.get("inputs")
    if not isinstance(inputs, dict) or "clip_index" not in inputs:
        return entry
    value = inputs["clip_index"]
    if type(value) is int and 0 <= value <= MAX_MOTION_CLIP:
        return entry
    try:
        index = resolve_integer(graph, value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Cannot resolve Load Latent clip_index ({error}). Use a fixed integer or Motion Context Clip Index.") from None
    if not 0 <= index <= MAX_MOTION_CLIP:
        raise ValueError(f"Load Latent clip_index must be between 0 and {MAX_MOTION_CLIP}")
    return {**entry, "inputs": {**inputs, "clip_index": index}}


def resolve_motion_load_indices(graph: Dict[str, Any]) -> Dict[str, Any]:
    """Give Load Latent a literal for IS_CHANGED, which receives None for links.

    Leave dynamic or invalid inputs wired for normal ComfyUI validation and execution.
    """
    resolved = graph
    for key, entry in graph.items():
        if not isinstance(entry, dict) or entry.get("class_type") != "MiniMaxH3MotionContextLoadLatent":
            continue
        try:
            loader = _motion_load_entry(graph, entry)
        except ValueError:
            continue
        if loader is entry:
            continue
        if resolved is graph:
            resolved = graph.copy()
        resolved[key] = loader
    return resolved


@dataclass(frozen=True)
class Resource:
    """Immutable source description; locations are relative and never capabilities."""

    id: str
    kind: str
    root: str
    path: str
    muted: bool = False
    crop: Optional[Tuple[int, int, int, int]] = None
    crop_basis_ratio: Optional[str] = None
    clip: Optional[Tuple[float, float]] = None
    include_audio: bool = False
    revision: str = ""


@dataclass(frozen=True)
class ResourceBundle:
    """Validated active resources grouped in H3 presentation order."""

    first: Optional[Resource] = None
    last: Optional[Resource] = None
    images: Tuple[Resource, ...] = ()
    videos: Tuple[Resource, ...] = ()
    audios: Tuple[Resource, ...] = ()
    version: int = 1

    def sources(self) -> Tuple[Resource, ...]:
        """Return active sources, including optional keyframes."""
        return tuple(item for item in (self.first, self.last) if item is not None) + self.images + self.videos + self.audios


EMPTY_RESOURCES = '{"version":1,"keyframes":{"first":null,"last":null},"references":[]}'
RESOURCE_LIMITS = {"image": 9, "video": 3, "audio": 3}


def auto_crop(width: int, height: int, aspect_ratio: str) -> Tuple[int, int, int, int]:
    """Find the largest centered integer crop using the exact named ratio."""
    if width < 1 or height < 1:
        raise ValueError("image dimensions must be positive")
    ratio = next(((w, h) for label, w, h in ASPECT_RATIOS if label == aspect_ratio), None)
    if ratio is None:
        raise ValueError("unknown aspect_ratio")
    rw, rh = ratio
    cw, ch = (min(width, height * rw // rh), height) if width * rh >= height * rw else (width, min(height, width * rh // rw))
    cw, ch = max(1, cw), max(1, ch)
    return ((width - cw) // 2, (height - ch) // 2, cw, ch)


def clip_interval(value: Any, duration: Optional[float] = None) -> Tuple[float, float]:
    """Validate a finite half-open source-relative selection."""
    if not isinstance(value, dict) or set(value) != {"start", "end"}:
        raise ValueError("clip needs start and end")
    start, end = value["start"], value["end"]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (start, end)) or not 0 <= start < end:
        raise ValueError("invalid clip interval")
    if duration is not None and end > duration + 1e-9:
        raise ValueError("clip exceeds source duration; reselect the resource")
    return float(start), float(end)


def parse_resource(value: Any, keyframe: bool = False) -> Resource:
    """Parse one untrusted source descriptor without opening the source."""
    if not isinstance(value, dict):
        raise TypeError("resource must be an object")
    common = {"id", "kind", "root", "path", "muted"}
    kind = value.get("kind")
    allowed = common | ({"crop", "crop_basis_ratio"} if keyframe else {"crop"}) if kind == "image" else common | {"clip"}
    if kind == "video":
        allowed |= {"include_audio"}
    if kind not in RESOURCE_LIMITS or (keyframe and kind != "image") or set(value) - allowed or not common <= set(value):
        raise ValueError("invalid resource fields or kind")
    if not isinstance(value["id"], str) or not 0 < len(value["id"]) <= 128:
        raise ValueError("invalid resource ID")
    if not isinstance(value["root"], str) or not value["root"] or type(value["muted"]) is not bool:
        raise ValueError("invalid resource root or mute state")
    path = relative_path(value["path"])
    crop = value.get("crop")
    if crop is not None:
        if not isinstance(crop, dict) or set(crop) != {"left", "top", "width", "height"}:
            raise ValueError("invalid crop")
        crop = tuple(crop[key] for key in ("left", "top", "width", "height"))
        if any(type(v) is not int for v in crop) or min(crop[:2]) < 0 or min(crop[2:]) < 1:
            raise ValueError("invalid crop pixels")
    basis = value.get("crop_basis_ratio")
    if basis is not None and basis not in ASPECT_RATIO_LABELS:
        raise ValueError("invalid crop basis ratio")
    include_audio = value.get("include_audio", kind == "video")
    if type(include_audio) is not bool:
        raise ValueError("invalid Include Audio value")
    return Resource(
        value["id"],
        kind,
        value["root"],
        path,
        value["muted"],
        crop,
        basis,
        clip_interval(value.get("clip")) if kind != "image" else None,
        include_audio,
    )


def parse_resources(text: str) -> Tuple[Optional[Resource], Optional[Resource], Tuple[Resource, ...]]:
    """Parse stored editing state without inspecting any filesystem sources."""
    if not isinstance(text, str) or len(text.encode("utf-8")) > 1024 * 1024:
        raise ValueError("resource state exceeds 1 MiB")

    def unique(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate resource state key")
            result[key] = value
        return result

    data = json.loads(text, object_pairs_hook=unique)
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "keyframes", "references"}
        or type(data["version"]) is not int
        or data["version"] != 1
    ):
        raise ValueError("unsupported resource state version or shape")
    keys, refs = data["keyframes"], data["references"]
    if not isinstance(keys, dict) or set(keys) != {"first", "last"} or not isinstance(refs, list) or len(refs) > 256:
        raise ValueError("invalid keyframes or more than 256 reference cards")
    first, last = (parse_resource(keys[key], True) if keys[key] is not None else None for key in ("first", "last"))
    references = tuple(parse_resource(value) for value in refs)
    all_items = tuple(item for item in (first, last) if item is not None) + references
    if len({item.id for item in all_items}) != len(all_items):
        raise ValueError("resource IDs must be unique")
    for kind, limit in RESOURCE_LIMITS.items():
        if sum(item.kind == kind and not item.muted for item in references) > limit:
            raise ValueError(f"too many active {kind} references (maximum {limit})")
    return first, last, references


def validate_bundle(bundle: ResourceBundle):
    """Validate custom-socket values independently of their producing node."""
    if not isinstance(bundle, ResourceBundle) or type(bundle.version) is not int or bundle.version != 1:
        raise ValueError("unsupported resources bundle")
    ids: Set[str] = set()
    for expected, values, keyframe, limit in (
        ("image", (bundle.first, bundle.last), True, 2),
        ("image", bundle.images, False, 9),
        ("video", bundle.videos, False, 3),
        ("audio", bundle.audios, False, 3),
    ):
        if not isinstance(values, tuple) or len(values) > limit:
            raise ValueError("resources exceed active reference capacities")
        for item in values:
            if item is None and keyframe:
                continue
            if (
                not isinstance(item, Resource)
                or item.kind != expected
                or item.muted
                or not isinstance(item.revision, str)
                or not item.revision
            ):
                raise ValueError("invalid active resource descriptor")
            data: Dict[str, Any] = {"id": item.id, "kind": item.kind, "root": item.root, "path": item.path, "muted": item.muted}
            if expected == "image":
                if item.crop is not None and (not isinstance(item.crop, tuple) or len(item.crop) != 4):
                    raise ValueError("invalid crop")
                data["crop"] = dict(zip(("left", "top", "width", "height"), item.crop)) if item.crop else None
                if keyframe:
                    data["crop_basis_ratio"] = item.crop_basis_ratio
            else:
                if not isinstance(item.clip, tuple) or len(item.clip) != 2:
                    raise ValueError("invalid clip")
                data["clip"] = dict(zip(("start", "end"), item.clip))
                if expected == "video":
                    data["include_audio"] = item.include_audio
            parse_resource(data, keyframe)
            if item.id in ids:
                raise ValueError("resource IDs must be unique")
            ids.add(item.id)


# Prompt Workbench contracts contain descriptions only; authorization and I/O stay in services.
WORKBENCH_ID = "ArisuMiniMaxH3PromptWorkbench"
MAX_PROMPT_CHARS = 65536
MOTION_WINDOWS = ("22", "5", "39", "56")
MOTION_SAMPLE_LIMIT = 10
MOTION_SAMPLE_STRIDE = FPS // 2
AGENT_IDS = ("codex", "grok")
BASIC_EFFORTS = ("low", "medium", "high")


class PreparationError(ValueError):
    """A safe, actionable preparation error that may be displayed to the user."""


class MotionFootageError(PreparationError):
    """The selected latent or saved video cannot supply usable tail images."""


def min_masked_frames(overlap_frames: int) -> int:
    """Return the shortest H3 sample that Motion Context can mask with Geiru drop."""
    if overlap_frames == 0:
        return align_frame_count(CLIP_FRAME_STEP + 1)
    if str(overlap_frames) not in MOTION_WINDOWS:
        raise ValueError("invalid Motion Context overlap")
    # The mask must occupy less than half of each latent. On the H3 clip grid
    # the longer audio hold (picture overlap plus the dropped tail) sets the minimum.
    return align_frame_count(2 * (overlap_frames + CLIP_FRAME_STEP) + 1)


def validate_masked_overlap(frame_count: int, overlap_frames: int):
    """Check sampled duration against the masked picture, sound and tail trim."""
    minimum = min_masked_frames(overlap_frames)
    if frame_count <= overlap_frames + CLIP_FRAME_STEP:
        raise ValueError("the overlap and tail trim leave no delivered frames")
    if frame_count < minimum:
        raise ValueError(f"a {overlap_frames}-frame masked hold requires at least {minimum} sampled frames")


def motion_tail(total_steps: int, overlap_frames: int, previous_head: int) -> Tuple[int, int, List[int]]:
    """Select the latent window and chronological stills within the previous clip's delivered picture."""
    try:
        total_frames = video_frame_count(total_steps)
    except ValueError as error:
        raise MotionFootageError("context latent has an invalid temporal phase") from error
    available = total_frames - CLIP_FRAME_STEP
    if available < MIN_CLIP_FRAMES:
        raise MotionFootageError("context latent has no phase-aligned tail after trimming")
    if available < overlap_frames:
        raise MotionFootageError(f"previous clip has only {available} frames after Geiru drop for a {overlap_frames}-frame masked hold")
    if available <= previous_head:
        raise MotionFootageError("the previous clip has no delivered frames after its recorded head and tail trim")
    decoded_frames = min(available, align_frame_count(MOTION_SAMPLE_LIMIT * MOTION_SAMPLE_STRIDE))
    visible = min(decoded_frames, available - previous_head, MOTION_SAMPLE_LIMIT * MOTION_SAMPLE_STRIDE)
    indices = list(reversed(range(decoded_frames - 1, decoded_frames - visible - 1, -MOTION_SAMPLE_STRIDE)))
    return video_latent_t(available) - video_latent_t(decoded_frames), decoded_frames, indices


def finalized_markdown(text: str) -> str:
    """Extract only a single fenced final response, never progress or thoughts."""
    match = re.fullmatch(r"\s*```(?:markdown|text)?[ \t]*\r?\n([\s\S]*?)\r?\n```\s*", text)
    if "ARISU_POLICY_REFUSAL" in text:
        raise ValueError("request refused by the prompt-only policy")
    content = match[1] if match else ""
    if not content.strip() or "```" in content or re.search(r"(?:^|(?<=\r))[ \t]*~{3,}", content, re.MULTILINE):
        raise ValueError("agent must return one nonempty fenced markdown block")
    if len(content) > MAX_PROMPT_CHARS:
        raise ValueError("agent prompt is too large")
    return content


_SOUND_FIELDS = ("overall_soundscape", "non_diegetic_music")
_WRITER_FIELDS = {
    "bundled:no-ref": ("integrated_multimodal_description", *_SOUND_FIELDS),
    "bundled:with-ref": ("subject_definitions", "summary", "retention_analysis", "detailed_description", *_SOUND_FIELDS),
}
_FIELD_LINE = re.compile(r"^[ \t]*(" + "|".join(sorted(set().union(*_WRITER_FIELDS.values()))) + r"):", re.MULTILINE)


def validate_writer_prompt(prompt: str, skill: str):
    """Check writer prose independently of its Markdown or structured-response envelope."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError("Expected one complete prompt of up to 65,536 characters.")
    if "ARISU_POLICY_REFUSAL" in prompt:
        raise ValueError("Request refused by Workbench policy.")
    if re.search(
        r"[\x00\ud800-\udfff]|```|^[ \t]*~{3,}|<\||"
        r"</?(?:think(?:ing)?|analysis|reasoning|tool(?:_calls?|_use|_response)?|function_call|invoke)(?:\s|/?>)|"
        r'"(?:tool_calls?|function_call|reasoning_content)"\s*:',
        prompt,
        re.IGNORECASE | re.MULTILINE,
    ):
        raise ValueError("The prompt contains invalid text, a nested fence, reasoning or a tool record.")
    expected = _WRITER_FIELDS.get(skill)
    if expected is None:
        return
    if len(prompt) > 7000:
        raise ValueError("The selected writer allows at most 7,000 characters per prompt.")
    headers = list(_FIELD_LINE.finditer(prompt))
    if tuple(match[1] for match in headers) != expected:
        raise ValueError("Return the selected writer's fields in order: " + ", ".join(expected))
    for i, match in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(prompt)
        if not prompt[match.end() : end].strip():
            raise ValueError("Complete all required fields of the selected writer.")


def writer_prompt(text: str, skill: str) -> str:
    """Extract one complete writer answer, retaining its indentation and line breaks."""
    prompt = finalized_markdown(text)
    validate_writer_prompt(prompt, skill)
    return prompt


def audio_sources(value: Any) -> Tuple[Tuple[Resource, ...], Dict[str, str]]:
    """Parse only explicitly selected, active, independent recordings and their notes."""
    if not isinstance(value, list) or not 1 <= len(value) <= 256:
        raise ValueError("Select independent audio references.")
    sources = []
    notes = {}
    for entry in value:
        if not isinstance(entry, dict) or entry.get("kind") != "audio" or "muted" in entry:
            raise ValueError("Select active standalone audio only.")
        fields = dict(entry)
        note = fields.pop("note", "")
        if not isinstance(note, str) or len(note) > 4096 or "\x00" in note:
            raise ValueError("Invalid audio note.")
        try:
            source = parse_resource({**fields, "muted": False})
        except OverflowError:
            raise ValueError("Invalid audio selection.") from None
        if source.id in notes or "\x00" in source.id:
            raise ValueError("Invalid or duplicate audio ID.")
        sources.append(source)
        notes[source.id] = note
    return tuple(sources), notes


def profile_reference(identifier: Any, revision: Any) -> Dict[str, str]:
    """Validate a saved selection without enabling audio services as writing agents."""
    for item in (identifier, revision):
        if not isinstance(item, str) or not 1 <= len(item) <= 256 or "\x00" in item:
            raise ValueError("Select a saved profile in Workbench.")
    return {"selection_id": identifier, "revision": revision}


def audio_options(value: Any, *, analyze: bool = False) -> Dict[str, Any]:
    """Writing accepts workflow results only. Only standalone analysis may select a service."""
    allowed = {"mode", "saved"}
    if analyze:
        allowed.update(("selection_id", "revision", "reanalyze"))
    if not isinstance(value, dict) or value.get("mode") != "voice_profile" or set(value) - allowed:
        raise ValueError("Invalid audio options. Use Analyze audio to request a new analysis.")
    saved = value.get("saved", [])
    if not isinstance(saved, list) or len(saved) > 64 or type(value.get("reanalyze", False)) is not bool:
        raise ValueError("Invalid saved voice selection.")
    # A workflow may have no compatible results left. An explicit empty list keeps
    # the writing review in place without selecting an upload destination.
    if not analyze and "saved" not in value:
        raise ValueError("Choose saved voice results for writing.")
    if analyze and (not saved or value.get("reanalyze") or "selection_id" in value or "revision" in value):
        profile_reference(value.get("selection_id"), value.get("revision"))
    return dict(value)


def workbench_options(value: Any) -> Dict[str, Any]:
    """Validate the generation snapshot without allowing executable configuration."""
    if not isinstance(value, dict):
        raise TypeError("invalid workbench settings")
    enabled = value.get("motion_enabled", True)
    if type(enabled) is not bool:
        raise ValueError("invalid motion_enabled")
    result = {"motion_enabled": enabled}
    if "audio_analysis" in value:
        result["audio_analysis"] = audio_options(value["audio_analysis"])
    for key, default, limit in (
        ("agent", "codex", 16),
        ("skill", "bundled:with-ref", 160),
        ("trigger_words", "", 16384),
        ("requirements", "", 32768),
        ("source_id", "", 256),
    ):
        item = value.get(key, default)
        if not isinstance(item, str) or len(item) > limit or "\x00" in item:
            raise ValueError("invalid " + key)
        result[key] = item
    if result["agent"] in ("api", "native"):
        result.update(profile_reference(value.get("selection_id"), value.get("revision")))
        if set(value) - set(result) - {"context_length", "reference_notes", "frame_picture_tags"}:
            raise ValueError("Unknown Workbench option. Configure the connection in Settings.")
    elif result["agent"] not in AGENT_IDS:
        raise ValueError("unsupported agent")
    length = str(value.get("context_length", "22"))
    if length not in MOTION_WINDOWS:
        raise ValueError("invalid motion context length")
    result["context_length"] = int(length)
    picture_tags = value.get("frame_picture_tags")
    if picture_tags in FRAME_TAG_MODES:
        result["frame_picture_tags"] = picture_tags
    notes = value.get("reference_notes", {})
    if not isinstance(notes, dict) or len(notes) > 256:
        raise ValueError("invalid reference notes")
    if any(not isinstance(k, str) or len(k) > 8192 or not isinstance(v, str) or len(v) > 4096 for k, v in notes.items()):
        raise ValueError("invalid reference note")
    result["reference_notes"] = dict(notes)
    return result


def preparation_graph(prompt: Any, node_id: str, motion_enabled: bool = True) -> Dict[str, Any]:
    """Prune to fixed preparation nodes, refusing samplers and output side effects."""
    if not isinstance(prompt, dict) or node_id not in prompt or len(prompt) > 10000:
        raise ValueError("workbench is absent from the prompt")
    root = prompt[node_id]
    if not isinstance(root, dict) or root.get("class_type") != WORKBENCH_ID:
        raise ValueError("invalid workbench target")
    allowed = {
        WORKBENCH_ID,
        "ArisuMiniMaxH3ResourceStudio",
        *VIDEO_SETTINGS_IDS,
        "MiniMaxH3MotionContextLoadLatent",
        "VAELoader",
        "PrimitiveNode",
        "PrimitiveBoolean",
        "PrimitiveInt",
        "PrimitiveFloat",
        "PrimitiveString",
        "StringConcatenate",
        "ArisuPathBuilder",
        "Reroute",
    }
    selected: Dict[str, Any] = {}
    visiting: Set[str] = set()

    def origin(link: Any) -> str:
        if not isinstance(link, list) or len(link) != 2 or not isinstance(link[0], str) or type(link[1]) is not int:
            raise ValueError("invalid preparation link")
        return link[0]

    def entry_type(key: str) -> str:
        entry = prompt.get(key)
        if not isinstance(entry, dict):
            raise TypeError("missing preparation source")
        return entry.get("class_type", "")

    def follow(link: Any) -> str:
        current = origin(link)
        seen: Set[str] = set()
        while entry_type(current) == "Reroute":
            if current in seen:
                raise ValueError("cyclic preparation graph")
            seen.add(current)
            inputs = list(prompt[current].get("inputs", {}).values())
            if len(inputs) != 1:
                raise ValueError("invalid reroute")
            current = origin(inputs[0])
        return entry_type(current)

    expected = {
        "context_latent": {"MiniMaxH3MotionContextLoadLatent"},
        "vae": {"VAELoader"},
        "resources": {"ArisuMiniMaxH3ResourceStudio"},
        "video_settings": set(VIDEO_SETTINGS_IDS),
    }
    root = copy.deepcopy(root)
    inputs = root.get("inputs", {})
    if not isinstance(inputs, dict):
        raise TypeError("invalid node inputs")
    # Older workflows can still submit the removed note fields, including links.
    inputs.pop("motion_notes", None)
    inputs.pop("motion_audio_notes", None)
    # Keep the widget position for saved workflows. Masked hold ignores this pinned-only input.
    if "audio_context_length" in inputs:
        inputs["audio_context_length"] = 0
    if not motion_enabled or not all(name in inputs for name in ("context_latent", "vae")):
        inputs.pop("context_latent", None)
        inputs.pop("vae", None)
    for name, types in expected.items():
        if name in inputs and follow(inputs[name]) not in types:
            raise ValueError("unsupported source for " + name)
    prompt = {**prompt, node_id: root}

    def visit(key: str):
        if key in visiting:
            raise ValueError("cyclic preparation graph")
        if key in selected:
            return
        entry = prompt.get(key)
        if not isinstance(entry, dict) or entry.get("class_type") not in allowed or not isinstance(entry.get("inputs"), dict):
            raise ValueError("unsupported preparation dependency")
        if key != node_id and entry["class_type"] == WORKBENCH_ID:
            raise ValueError("nested workbench dependency")
        # Freeze only a reachable loader before traversing its dependencies.
        # Integer producers never need permission to execute in the private queue.
        if entry["class_type"] == "MiniMaxH3MotionContextLoadLatent":
            entry = _motion_load_entry(prompt, entry)
        visiting.add(key)
        for value in entry["inputs"].values():
            if isinstance(value, list):
                visit(origin(value))
        visiting.remove(key)
        selected[key] = copy.deepcopy(entry)

    visit(node_id)
    return selected


def selflift_tile_regions(length: int, tile_count: int = 2) -> List[Tuple[int, int]]:
    """Split a latent axis into overlapping regions aligned to two-cell H3 patches."""
    patches = (length + 1) // 2
    tile_count = max(1, min(tile_count, max(1, patches // 2)))
    if patches < 4 or tile_count <= 1:
        return [(0, length)]
    overlap = min(4, max(1, patches // 8))
    regions = []
    for index in range(tile_count):
        start = max(0, index * patches // tile_count - overlap) * 2
        end = min(patches, (index + 1) * patches // tile_count + overlap) * 2
        end = min(end, length)
        regions.append((start, end))
    regions[-1] = (regions[-1][0], length)
    return regions
