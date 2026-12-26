"""Discover and run ComfyUI text generators without loading weights during setup."""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

import comfy.model_management
import folder_paths
import nodes
import numpy as np
import torch
from PIL import Image

from .agent_backends import GenerationRequest
from .workbench_execution import NativeError, check_executor, queue_native

_SAMPLING = ("seed", "temperature", "top_p", "top_k", "min_p", "repetition_penalty", "presence_penalty")
_UNAVAILABLE = "This ComfyUI installation does not expose a compatible text loader and generator."


def _generator() -> Any:
    """Prefer the current autogrow interface and support the older single-image node."""
    return nodes.NODE_CLASS_MAPPINGS.get("TextGenerateV2") or nodes.NODE_CLASS_MAPPINGS.get("TextGenerate")


def _choices(values: List[str]) -> Dict[str, Any]:
    return {"default": values[0], "options": list(values)}


def _number(field: Any) -> Dict[str, Any]:
    kind, spec = field
    upper = min(spec["max"], (1 << 53) - 1)  # A browser must preserve the exact seed.
    return {"default": spec["default"], "min": spec["min"], "max": upper, "step": spec.get("step", 1 if kind == "INT" else 0.01)}


def _image_slots(optional: Dict[str, Any]) -> List[str]:
    if "images" in optional:
        return optional["images"][1]["template"]["names"]
    return ["image"] if "image" in optional else []


def _controls(loader: Dict[str, Any], generator: Dict[str, Any]) -> Dict[str, Any]:
    """Derive loader, template and generation controls from the installed node schemas."""
    required, optional = generator["required"], generator.get("optional", {})
    limits = _number(required["max_length"])
    limits["default"] = min(4096, limits["max"])
    slots = len(_image_slots(optional))
    controls = {
        "type": _choices(loader["required"]["type"][0]),
        "context_tokens": {"default": 65536, "min": 1, "max": 1048576, "step": 1},
        "output_tokens": limits,
        "max_images": {"default": slots, "min": 0, "max": slots, "step": 1},
    }
    if "device" in loader.get("optional", {}):
        controls["device"] = _choices(loader["optional"]["device"][0])
    modes = required["sampling_mode"][1]["options"]
    controls["sampling_mode"] = _choices([mode["key"] for mode in modes])
    for mode in modes:
        if mode["key"] == "on":
            for group in mode["inputs"].values():
                for name in _SAMPLING:
                    if name in group:
                        controls[name] = _number(group[name])
    for name in ("thinking", "use_default_template"):
        if name in optional:
            controls[name] = {"default": optional[name][1]["default"]}
    if "mtp" in optional:
        controls["mtp"] = _choices(optional["mtp"][1]["options"])
    return controls


def _model(name: str) -> Dict[str, str]:
    """Hash a loader-relative identity separately from the currently installed revision."""
    path = Path(folder_paths.get_full_path_or_raise("text_encoders", name))
    info = path.stat()
    identity = hashlib.sha256(("CLIPLoader\0" + name).encode()).hexdigest()
    version = (identity, str(path.resolve()), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return {"id": identity, "label": name, "revision": hashlib.sha256(repr(version).encode()).hexdigest()}


def catalog() -> Dict[str, Any]:
    """List every current loader candidate. Listing never probes weights or starts inference."""
    try:
        check_executor()
    except ValueError:
        return {"models": [], "controls": {}, "reason": "Local generation requires a compatible ComfyUI executor."}
    try:
        loader = nodes.NODE_CLASS_MAPPINGS["CLIPLoader"].INPUT_TYPES()
        controls = _controls(loader, _generator().INPUT_TYPES())
        models = []
        for name in loader["required"]["clip_name"][0]:
            try:
                models.append(_model(name))
            except (OSError, UnicodeError):
                # One stale entry must not disable other generators during refresh.
                continue
        return {"models": models, "controls": controls, "reason": "" if models else "No installed text encoders are available."}
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError):
        return {"models": [], "controls": {}, "reason": _UNAVAILABLE}


def _option(value: Any, spec: Dict[str, Any]) -> bool:
    if "options" in spec:
        return isinstance(value, str) and value in spec["options"]
    if type(spec["default"]) is bool:
        return type(value) is bool
    if type(value) not in (int, float) or (spec["step"] == 1 and type(value) is not int):
        return False
    return spec["min"] <= value <= spec["max"]


def resolve(selection_id: str, options: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve a direct or saved choice against the same current installation snapshot."""
    available = catalog()
    model = next((item for item in available["models"] if item["id"] == selection_id), None)
    if model is None:
        raise NativeError(available["reason"] or "Local model unavailable. Refresh the list and select an installed model.")
    controls = available["controls"]
    if not isinstance(options, dict) or options.keys() - controls.keys():
        raise NativeError("Choose supported local generation options.")
    effective = {}
    for name, spec in controls.items():
        value = options.get(name, spec["default"])
        if not _option(value, spec):
            raise NativeError(f"Choose a valid local {name} setting.")
        effective[name] = value
    if effective["output_tokens"] >= effective["context_tokens"]:
        raise NativeError("Reserve space for the local prompt inside the context window.")
    return {
        "id": model["id"],
        "model": model["label"],
        "revision": model["revision"],
        "options": effective,
        "capabilities": {
            "vision": effective["max_images"] > 0,
            "max_images": effective["max_images"],
            "context_tokens": effective["context_tokens"],
            "max_output_tokens": controls["output_tokens"]["max"],
            "max_request_bytes": 2 * 1024 * 1024 * 1024,
            "image_types": ["image/webp"],
        },
        "generation": {"output_tokens": effective["output_tokens"], "structured_output": "fenced_json"},
    }


def _revalidate(selection: Dict[str, Any]):
    current = resolve(selection["id"], selection["options"])
    if any(current[key] != selection[key] for key in ("model", "revision", "options", "capabilities")):
        raise NativeError("The local model or its controls changed. Refresh and select the model again.")


def _token_counts(tokens: Any, references: Set[int]) -> Tuple[int, int]:
    """Count text positions and visual placeholders in ComfyUI's token-weight batches."""
    if isinstance(tokens, dict):
        if tokens.get("type") == "image" and tokens.get("data") is not None:
            return tokens.get("max_soft_tokens", 1), 1
        tokens = tokens.values()
    elif isinstance(tokens, tuple):
        return _token_counts(tokens[0], references)
    elif isinstance(tokens, torch.Tensor):
        # Some native tokenizers return the original images separately from text tokens.
        return 0, int(id(tokens) in references)
    elif not isinstance(tokens, list):
        return int(isinstance(tokens, int)), 0
    total = images = 0
    for group in tokens:
        size, seen = _token_counts(group, references)
        total += size
        images += seen
    return total, images


class _CheckedClip:
    """Observe token limits while ComfyUI owns templates, sampling and answer extraction."""

    def __init__(self, clip: Any, options: Dict[str, Any], images: int):
        self.clip = clip
        self.options = options
        self.images = images

    def tokenize(self, text: str, **kwargs: Any) -> Any:
        tokens = self.clip.tokenize(text, **kwargs)
        references = {id(image) for image in kwargs.get("images", [])}
        if kwargs.get("image") is not None:
            references.add(id(kwargs["image"]))
        total, images = _token_counts(tokens, references)
        if images != self.images:
            raise NativeError("This local model and template cannot accept the approved images. Choose a compatible vision model.")
        if total + self.options["output_tokens"] > self.options["context_tokens"]:
            raise NativeError("The tokenized prompt exceeds the local context budget. Reduce the input or output allowance.")
        return tokens

    def generate(self, tokens: Any, **kwargs: Any) -> Any:
        try:
            generated = self.clip.generate(tokens, **kwargs)
        except (AttributeError, NotImplementedError):
            raise NativeError("This encoder cannot generate text. Check the loader mode or select a text generator.") from None
        if len(generated) >= self.options["output_tokens"]:
            raise NativeError("Local generation reached the output limit. Increase the token allowance and try again.")
        return generated

    def decode(self, *args: Any, **kwargs: Any) -> str:
        return self.clip.decode(*args, **kwargs)


def _image(path: Path) -> torch.Tensor:
    with Image.open(path, formats=["WEBP"]) as image:
        return torch.from_numpy(np.array(image.convert("RGB"))).unsqueeze(0).float().div_(255.0)


def _escape(text: str) -> str:
    """Prevent injected chat markup and ComfyUI embedding lookups inside creative text."""
    text = re.sub(r"<(?!(?:(?:Picture|Video|Audio)(?:\s+\d+|:[\w-]+)|Subject \d+|/?d)>)", r"\\u003c", text)
    return re.sub(r"embedding:", r"embedding\\u003a", text, flags=re.IGNORECASE)


def _infer(selection: Dict[str, Any], request: GenerationRequest, job: Any, deadline: float) -> str:
    _revalidate(selection)
    options = selection["options"]
    if len(request.images) > options["max_images"]:
        raise NativeError("The selected local generator cannot accept this many images.")
    loading = {key: options[key] for key in ("type", "device") if key in options}
    generator = _generator()
    optional = generator.INPUT_TYPES().get("optional", {})
    try:
        # A writer batch has a single frozen loader selection. Share only the managed CLIP
        # object for consecutive calls, never a conversation, image tensor or model state.
        batch = getattr(job, "generation", None) if request.stage == "write" else None
        clip = batch.writer_clip if batch else None
        if clip is None:
            clip = nodes.NODE_CLASS_MAPPINGS["CLIPLoader"]().load_clip(clip_name=selection["model"], **loading)[0]
            if batch:
                batch.writer_clip = clip
        _revalidate(selection)
        if not callable(getattr(clip, "generate", None)):
            raise NativeError("This encoder provides conditioning only. Select a local text generator.")
        params = {key: options[key] for key in ("thinking", "use_default_template", "mtp") if key in options}
        images = [_image(path) for path in request.images]
        if "images" in optional:
            params["images"] = dict(zip(_image_slots(optional), images))
        elif images:
            params["image"] = images[0]
        prompt = _escape(request.text)
        if "system_prompt" in optional and options.get("use_default_template", True):
            params["system_prompt"] = _escape(request.system)
        else:
            prompt = _escape(request.system) + "\n\n" + prompt
        sampling = {"sampling_mode": options["sampling_mode"]}
        if options["sampling_mode"] == "on":
            sampling.update({name: options[name] for name in _SAMPLING if name in options})
        if job.cancelled.is_set() or time.monotonic() >= deadline:
            raise NativeError("Local generation cancelled or timed out.")
        # The public node creates fresh state. Only output zero is a final answer.
        output = generator.execute(
            clip=_CheckedClip(clip, options, len(images)),
            prompt=prompt,
            max_length=options["output_tokens"],
            sampling_mode=sampling,
            **params,
        )[0]
        if not isinstance(output, str) or not output.strip() or "<think>" in output:
            raise NativeError("Local generation did not produce a complete answer.")
        return output
    except (comfy.model_management.InterruptProcessingException, NativeError):
        raise
    except Exception as error:  # noqa: BLE001 - never publish native loader details in queue history
        if isinstance(error, MemoryError) or comfy.model_management.is_oom(error):
            raise NativeError("Local generation ran out of memory. Choose a smaller model or visual budget.") from None
        raise NativeError("This local selection could not generate text. Check the loader mode, model and input capabilities.") from None


def generate(server: Any, job: Any, selection: Dict[str, Any], request: GenerationRequest, deadline: float) -> str:
    """Submit a fresh private call, waiting for owned work to exit even on cancellation."""
    _revalidate(selection)
    answer = queue_native(server, job, request.stage, deadline, lambda: _infer(selection, request, job, deadline))
    _revalidate(selection)
    return answer
