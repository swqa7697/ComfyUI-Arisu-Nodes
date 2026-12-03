"""Verify the SelfLift resolution transition with real Euler steps and small CPU latents."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import comfy.latent_formats
import comfy.model_base
import comfy.model_management
import comfy.model_patcher
import comfy.model_sampling
import comfy.ops
import comfy.sample
import comfy.samplers
import comfy.utils
import folder_paths
import latent_preview
import pytest
import torch
from comfy.ldm.minimax.model import PackedLayout
from comfy.ldm.minimax.vae import MiniMaxH3VideoVAE
from comfy.nested_tensor import NestedTensor
from comfy_extras.nodes_custom_sampler import Guider_Basic

from src.arisu_nodes.minimax_h3 import nodes as h3
from src.arisu_nodes.minimax_h3 import selflift_sampling, selflift_tiling, selflift_upscaler
from src.arisu_nodes.minimax_h3.core import video_frame_count
from src.arisu_nodes.minimax_h3.selflift_guides import calibrate_motion_lift, encode_masked_prefix, match_masked_lift, prepare_keyframes

pytestmark = pytest.mark.comfyui


class VideoVae:
    """Expose each frame as pixels and give the re-encoded anchor a distinct value."""

    device = torch.device("cpu")
    vae_dtype = torch.float32

    def spacial_compression_encode(self) -> int:
        return 1

    def decode(self, latent: torch.Tensor) -> torch.Tensor:
        return latent.movedim(1, -1)

    def encode(self, pixels: torch.Tensor) -> torch.Tensor:
        self.anchor = pixels.movedim(-1, 0).unsqueeze(0) + 0.1
        return self.anchor


class CpuH3(comfy.model_base.MiniMaxH3):
    """Use the host H3 mask and latent scaling code with a small deterministic prediction."""

    def __init__(self, offset: float):
        torch.nn.Module.__init__(self)
        self.model_sampling = comfy.model_sampling.CONST()
        self.model_sampling.sigma_max = 1.0
        self.latent_format = comfy.latent_formats.MiniMaxH3AV()
        self.latent_shapes = None
        self.diffusion_model = SimpleNamespace(patch_size=(1, 2, 2), dtype=torch.float32)
        self.offset = offset


def patcher(offset: float) -> comfy.model_patcher.ModelPatcher:
    return comfy.model_patcher.ModelPatcher(CpuH3(offset), VideoVae.device, VideoVae.device)


def cpu_euler(guider, noise, latent_image, sampler, sigmas, denoise_mask, callback, disable_pbar, seed, latent_shapes, record):
    """Run ComfyUI's mask injection, clean prediction blend, and Euler with a CPU denoiser."""
    model = guider.inner_model = guider.model_patcher.model
    model.latent_shapes = latent_shapes
    guider.predict_noise = lambda state, timestep, model_options, seed: state * 0.5 + model.offset

    def report(step, prediction, state, total):
        record(model, latent_shapes, denoise_mask, state, prediction)
        if callback is not None:
            callback(step, prediction, state, total)

    result = sampler.sample(
        guider, sigmas, {"seed": seed}, report, noise, model.process_latent_in(latent_image), denoise_mask, disable_pbar=True
    )
    return model.process_latent_out(result)


def test_progressive_euler_lifts_video_and_continues_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    video = torch.linspace(-1, 1, 3 * 2 * 4 * 8).reshape(1, 3, 2, 4, 8)
    audio = torch.linspace(0, 1, 10).reshape(1, 1, 2, 5)
    mask = torch.ones(1, 4, 8)
    mask[:, :, :2] = 0
    keep = (mask == 0).expand_as(video)
    latent = {"samples": NestedTensor([video, audio]), "noise_mask": mask, "batch_index": [0]}
    keyframe = video[:, :, :1].clone()
    source_pixels = torch.full((1, 4, 8, 3), 0.5)
    cond = [(None, {"minimax_keyframes": [{"latent": keyframe}], "arisu_keyframe_pixels": [(keyframe, source_pixels)]})]
    sigmas = torch.tensor([1.0, 0.75, 0.5, 0.25, 0.0])
    evaluations = []
    progress = []

    def outer_sample(
        guider: Any,
        noise: torch.Tensor,
        latent_image: torch.Tensor,
        sampler: Any,
        sigmas: torch.Tensor,
        denoise_mask: Any,
        callback: Callable[..., Any],
        disable_pbar: bool,
        seed: int,
        latent_shapes: List[torch.Size],
    ) -> torch.Tensor:
        # Inspect the real conditioning at each resolution before the CPU denoiser runs.
        assert guider.cfg == 1.0 and set(guider.conds) == {"positive"}
        key = guider.conds["positive"][0]["minimax_keyframes"][0]["latent"]
        assert key.shape[-2:] == latent_shapes[0][-2:]
        if key.shape == keyframe.shape:
            torch.testing.assert_close(key, keyframe)
        else:
            # Encode the original fitted pixels at the low resolution, independently of the high latent.
            torch.testing.assert_close(key, torch.full_like(key, 0.6))

        def record(model, shapes, _mask, state, prediction):
            evaluations.append((model.offset, comfy.utils.unpack_latents(state, shapes), comfy.utils.unpack_latents(prediction, shapes)))

        return cpu_euler(guider, noise, latent_image, sampler, sigmas, denoise_mask, callback, disable_pbar, seed, latent_shapes, record)

    def preview(step: int, x0: NestedTensor, _x: NestedTensor, total: int):
        assert x0.unbind()[0].shape == video.shape
        progress.append((step, total))

    monkeypatch.setattr(comfy.samplers.CFGGuider, "outer_sample", outer_sample)
    monkeypatch.setattr(latent_preview, "prepare_callback", lambda *_args: preview)
    monkeypatch.setattr(comfy.model_management, "intermediate_device", lambda: VideoVae.device)
    monkeypatch.delenv("SELFLIFT_DEBUG", raising=False)
    vae = VideoVae()
    kwargs = {
        "model": patcher(0.1),
        "conditioning": cond,
        "vae": vae,
        "latent_image": latent,
        "sampler": comfy.samplers.sampler_object("euler"),
        "sigmas": sigmas,
        "seed": (1 << 64) - 1,
        "transition_step": 2,
        "lowres_scale": 0.5,
        "rho": 0.5,
        "w_min": 1.0,
        "w_max": 1.0,
        "upscaler_model": "none",
        "model_hires": patcher(0.2),
    }
    sample = h3.ArisuMiniMaxH3SelfLiftProgressiveSampler.execute
    result = sample(**kwargs)[0]
    assert progress == [(0, 4), (1, 4), (2, 4), (3, 4)]
    assert [offset for offset, _, _ in evaluations] == [0.1, 0.1, 0.2, 0.2]
    _, (_, low_audio), (low_x0, audio_x0) = evaluations[1]
    _, (video_resume, audio_resume), _ = evaluations[2]
    assert low_x0.shape == (1, 3, 2, 2, 4)

    # Reconstruct the expected transition independently. The most inconsistent half of
    # the generate region receives the pixel anchor and the keep region keeps its source.
    direct = low_x0.repeat_interleave(2, dim=-1).repeat_interleave(2, dim=-2)
    risk = (vae.anchor - direct).abs().mean(dim=1, keepdim=True)
    selected = risk >= torch.quantile(risk[~keep[:, :1]], 0.5)
    corrected = torch.where(keep, video, torch.where(selected, vae.anchor, direct))
    transition_noise = comfy.sample.prepare_noise(video, 0, [0])
    torch.testing.assert_close(video_resume, 0.5 * corrected + 0.5 * transition_noise)
    torch.testing.assert_close(audio_resume, audio_x0 + (low_audio - audio_x0) * (0.5 / 0.75))
    final_video, final_audio = result["samples"].unbind()
    torch.testing.assert_close(final_video[keep], video[keep])
    assert final_audio.shape == audio.shape and result["noise_mask"] is mask and result["batch_index"] == [0]
    assert cond[0][1]["minimax_keyframes"][0]["latent"] is keyframe

    for overrides, error in [
        ({"rho": 0.0}, "rho"),
        ({"latent_image": {**latent, "noise_mask": torch.full_like(mask, float("nan"))}}, "noise_mask"),
        ({"transition_step": 4}, "transition_step"),
        ({"sampler": comfy.samplers.sampler_object("heun")}, "Euler"),
    ]:
        with pytest.raises(ValueError, match=error):
            sample(**(kwargs | overrides))

    # The outer-sampler double above exercises the transition. Drive the high-resolution
    # diffusion wrapper separately to inspect the conditioning actually seen by each tile.
    check_masked_audio_video(monkeypatch, sample)
    check_motion_context_tiles()
    check_motion_guides(caplog, monkeypatch)
    check_motion_calibration_sampling(monkeypatch)
    check_native_learned_lift(tmp_path, monkeypatch)


def check_motion_guides(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch):
    class MotionVae(VideoVae):
        def __init__(self):
            self.encoded_frames = []
            self.decoded_latents = []
            self.latent_channels = 3

        def decode(self, latent: torch.Tensor) -> torch.Tensor:
            self.decoded_latents.append(latent)
            frames = video_frame_count(latent.shape[2])
            pixels = torch.arange(frames, dtype=latent.dtype).view(-1, 1, 1, 1)
            return pixels.expand(frames, *latent.shape[-2:], 3)

        def encode(self, pixels: torch.Tensor) -> torch.Tensor:
            self.encoded_frames.append(pixels)
            # Select the first pixel frame of each H3 token in a 22-frame guide.
            encoded = pixels[[0, 1, 5, 9, 13, 17, 18]].movedim(-1, 0).unsqueeze(0)
            return encoded.repeat(1, self.latent_channels // 3, 1, 1, 1)

    vae = MotionVae()
    previous = torch.randn(1, 3, 12, 4, 8, generator=torch.Generator().manual_seed(17))
    audio = torch.ones(1, 1, 2)
    offsets = [0, 1, 5, 9, 13, 17, 18]
    tail = previous[:, :, -7:].split(1, dim=2)
    keys = [{"resolved_frame_index": offset, "latent": token.clone()} for offset, token in zip(offsets, tail)]
    keys[0]["audio_latent"] = audio
    sound = {"resolved_frame_index": -2.4, "audio_latent": audio}
    keys.insert(0, sound)
    cond = [(None, {"minimax_keyframes": keys})]
    context = {"samples": [previous[0], audio]}
    low = prepare_keyframes(cond, vae, 2, 4, context, 22)
    assert len(vae.encoded_frames) == 1
    pixels = vae.encoded_frames[0]
    assert pixels.shape == (22, 2, 4, 3)
    torch.testing.assert_close(pixels[:, 0, 0, 0], torch.arange(17, 39).float())
    low_keys = low[0][1]["minimax_keyframes"]
    assert low_keys[0] is sound and low_keys[1]["audio_latent"] is audio
    for i, offset in enumerate(offsets, start=1):
        assert low_keys[i]["resolved_frame_index"] == offset
        torch.testing.assert_close(low_keys[i]["latent"], torch.full((1, 3, 1, 2, 4), 17.0 + offset))
        torch.testing.assert_close(keys[i]["latent"], tail[i - 1])

    # The same pinned rows can come from a window ending before the source's last cycle.
    earlier = torch.cat([previous, torch.full_like(previous[:, :, :5], 7.0)], dim=2)
    prepare_keyframes(cond, vae, 2, 4, {"samples": [earlier, audio]}, 22)
    torch.testing.assert_close(vae.encoded_frames[-1], pixels)
    # Unrelated history only loses warmup. Decode the actual guide tokens in that case.
    prepare_keyframes(cond, vae, 2, 4, {"samples": [previous + 1, audio]}, 22)
    torch.testing.assert_close(vae.encoded_frames[-1][:, 0, 0, 0], torch.arange(22).float())
    prepare_keyframes(cond, vae, 2, 4, None, 22)
    torch.testing.assert_close(vae.encoded_frames[-1][:, 0, 0, 0], torch.arange(22).float())

    # A replacement from an external node can reuse the position of an Arisu still.
    # Only the surviving guide's own pixels may replace the latent resize.
    orphan_pixels = [(previous[:, :, :1], torch.zeros(1, 4, 8, 3))]
    legacy = [(None, {"minimax_keyframes": [keys[1]], "arisu_keyframe_pixels": orphan_pixels})]
    low = prepare_keyframes(legacy, vae, 2, 4, None, 0)
    torch.testing.assert_close(low[0][1]["minimax_keyframes"][0]["latent"].mean((-1, -2)), tail[0].mean((-1, -2)))
    assert len(vae.encoded_frames) == 4
    assert prepare_keyframes([(None, {})], vae, 2, 4, context, 22) == [(None, {})]
    lazy = h3.ArisuMiniMaxH3SelfLiftProgressiveSampler.check_lazy_status
    assert lazy(trim_frames=22) == lazy(trim_frames=0, context_latent=None) == []
    assert lazy(trim_frames=22, conditioning=cond, context_latent=None) == ["context_latent"]
    assert lazy(trim_frames=22, conditioning=[(None, {})], context_latent=None) == []

    # The masked hold carries these same 7 tokens from before Geiru's dropped cycle.
    # Check the actual clean latent entering both native Euler stages, independently of keyframe conditioning.
    held = previous[:, :, 5:12]
    video = torch.cat([held, torch.zeros_like(previous[:, :, :10])], dim=2)
    sound = torch.ones(1, 4, 2, 65)
    mask = torch.ones_like(video)
    mask[:, :, :7] = 0
    latent = {"samples": NestedTensor([video, sound]), "noise_mask": NestedTensor([mask, torch.ones_like(sound)])}
    inputs = {"trim_frames": 22, "latent_image": latent, "lowres_scale": 0.5, "conditioning": [(None, {})], "vae": vae}
    assert lazy(**inputs, context_latent=None) == ["context_latent"]
    assert lazy(**(inputs | {"lowres_scale": 1.0}), context_latent=None) == []
    mask[:, 2, 7, -1, -1] = 0.25
    assert lazy(**inputs, context_latent=None) == []
    mask[:, 2, 7, -1, -1] = 1
    clean = []
    euler_states = []

    def inspect_stages(guider, noise, latent_image, sampler, sigmas, denoise_mask, callback, disable_pbar, seed, latent_shapes):
        clean.append(comfy.utils.unpack_latents(latent_image, latent_shapes)[0].clone())

        def record(_model, _shapes, _mask, state, _prediction):
            euler_states.append(state.clone())

        return cpu_euler(guider, noise, latent_image, sampler, sigmas, denoise_mask, callback, disable_pbar, seed, latent_shapes, record)

    with monkeypatch.context() as patch:
        patch.setattr(comfy.samplers.CFGGuider, "outer_sample", inspect_stages)
        patch.setattr(latent_preview, "prepare_callback", lambda *_args: lambda *_values: None)
        sampling = {
            "model": patcher(0.1),
            "sampler": comfy.samplers.sampler_object("euler"),
            "sigmas": torch.tensor([1.0, 0.75, 0.5, 0.25, 0.0]),
            "seed": 17,
            "transition_step": 2,
            "rho": 0.5,
            "w_min": 0.0,
            "w_max": 0.0,
            "upscaler_model": "none",
        }
        sample = h3.ArisuMiniMaxH3SelfLiftProgressiveSampler.execute
        output = sample(**inputs, **sampling, context_latent={"samples": [earlier, sound]})[0]
        torch.testing.assert_close(vae.decoded_latents[-1], earlier)
        torch.testing.assert_close(vae.encoded_frames[-1], pixels)

        # With neither optional input connected, recognize the full H3 AV hold and decode its own head.
        full_video = video.repeat(1, 8, 1, 1, 1)
        full_sound = torch.ones(1, 32, 2, 93)
        full_mask = mask.repeat(1, 8, 1, 1, 1)
        release = torch.ones_like(full_sound)
        release[..., :37] = 0
        release[..., 37:39] = torch.tensor([0.25, 0.75])
        joint = {"samples": NestedTensor([full_video, full_sound]), "noise_mask": NestedTensor([full_mask, release])}
        implicit = {k: v for k, v in inputs.items() if k != "trim_frames"} | {"latent_image": joint}
        vae.latent_channels = 24
        assert lazy(**implicit, context_latent=None) == ["context_latent"]
        sample(**implicit, **sampling)
        torch.testing.assert_close(vae.decoded_latents[-1], full_video[:, :, :7])
        torch.testing.assert_close(clean[2][0, 0, :7, 0, 0], torch.tensor(offsets).float())
        for changed in (full_mask[:, 2, :1, 0, 0], release[:, 0, 0, :1]):
            changed.fill_(0.5)
            assert lazy(**implicit, context_latent=None) == []
            changed.zero_()
        release.fill_(1)
        assert lazy(**implicit, context_latent=None) == []
        assert lazy(**(implicit | {"latent_image": {"samples": full_video, "noise_mask": full_mask}}), context_latent=None) == []
        vae.latent_channels = 3

        def lift(tokens: torch.Tensor, size: Tuple[int, int], **_options: Any) -> torch.Tensor:
            return torch.nn.functional.interpolate(tokens, size=(tokens.shape[2], *size), mode="nearest")

        patch.setattr(h3, "learned_latent_lift", lift)
        sampling.update(rho=0.0, w_min=0.5, w_max=1.0, upscaler_model="test.safetensors")

        def render(
            history: Optional[torch.Tensor], scale: float = 1.0, **overrides: Any
        ) -> Tuple[Sequence[torch.Tensor], List[torch.Tensor]]:
            context = {"samples": [history, sound]} if history is not None else None
            encodes, decodes = len(vae.encoded_frames), len(vae.decoded_latents)
            euler_states.clear()
            options = inputs | sampling | {"lowres_scale": scale, "context_latent": context} | overrides
            result = sample(**options)[0]["samples"].unbind()
            # Only a resized hold needs its existing decoder warmup and encoder pass.
            expected_calls = (1, 1) if scale < 1.0 else (0, 0)
            assert (len(vae.encoded_frames) - encodes, len(vae.decoded_latents) - decodes) == expected_calls
            return result, euler_states.copy()

        # A continuation from the same held window can also carry the discarded five-token Geiru cycle.
        shift = torch.tensor([0.08, -0.06, 0.04]).view(1, 3, 1, 1, 1)

        def with_drop(sampled_video: torch.Tensor) -> torch.Tensor:
            first = sampled_video[:, :, 7:8].mean((-2, -1), keepdim=True) + shift
            # A later dropped step has a different level. Only the first corresponds to the join.
            dropped = first.expand(1, 3, 5, 4, 8).clone()
            dropped[:, :, 1:] += 1
            return torch.cat((previous, dropped), dim=2)

        for scale in (0.5, 1.0):
            (baseline, baseline_audio), original_states = render(previous, scale)
            (joined, audio_out), joined_states = render(with_drop(baseline), scale)
            assert len(original_states) == len(joined_states) == 4
            assert all(torch.equal(a, b) for a, b in zip(original_states, joined_states))
            assert torch.equal(joined[:, :, :7], baseline[:, :, :7]) and torch.equal(audio_out, baseline_audio)
            torch.testing.assert_close(joined[:, :, 7:] - baseline[:, :, 7:], shift.expand_as(joined[:, :, 7:]), rtol=0, atol=1e-6)

        # On the full grid a completed run can use a wired predecessor without invoking the VAE.
        # A partial schedule must return its still-noisy native state, including with an exact match.
        full_grid = inputs | {"lowres_scale": 1.0, "context_latent": None}
        partial = torch.tensor([1.0, 0.75, 0.5, 0.25, 0.125])
        assert lazy(**full_grid, sigmas=sampling["sigmas"]) == ["context_latent"]
        assert lazy(**full_grid, sigmas=partial) == []
        assert lazy(**inputs, context_latent=None, sigmas=partial) == ["context_latent"]
        (unfinished, unfinished_audio), _ = render(previous, sigmas=partial)
        (untouched, audio_out), _ = render(with_drop(unfinished), sigmas=partial)
        assert torch.equal(untouched, unfinished) and torch.equal(audio_out, unfinished_audio)

        # Unknown, unrelated or strongly mismatched history leaves both sampled streams intact.
        mismatched = with_drop(baseline)
        mismatched[:, 0, -5] += 100
        for invalid in (None, with_drop(baseline) + 1, mismatched):
            (untouched, audio_out), _ = render(invalid)
            assert torch.equal(untouched, baseline) and torch.equal(audio_out, baseline_audio)

        # Repeating the same five tokens makes both the dropped and undropped alignment exact.
        cycle = previous[:, :, :5]
        repeated = torch.cat((cycle, cycle, cycle[:, :, :2]), dim=2)
        ambiguous = {**latent, "samples": NestedTensor([torch.cat((repeated[:, :, :7], video[:, :, 7:]), dim=2), sound])}
        (unmatched, _), _ = render(None, latent_image=ambiguous)
        (untouched, _), _ = render(repeated, latent_image=ambiguous)
        assert torch.equal(untouched, unmatched)
    torch.testing.assert_close(clean[0][:, :, :7], pixels[offsets].movedim(-1, 0).unsqueeze(0))
    assert not torch.count_nonzero(clean[0][:, :, 7:])
    torch.testing.assert_close(clean[1], video, rtol=0, atol=0)
    torch.testing.assert_close(output["samples"].unbind()[0][:, :, :7], held)
    # An unrelated or absent predecessor must never supply picture or decoder history.
    for context in ({"samples": [earlier + 1, sound]}, None):
        encode_masked_prefix(held, vae, context, 2, 4)
        torch.testing.assert_close(vae.decoded_latents[-1], held)
        torch.testing.assert_close(vae.encoded_frames[-1][:, 0, 0, 0], torch.arange(22).float())

    # Use the stock temporal decoder's actual chunk/blend schedule. Synthetic chunks expose
    # their first token, so a missing preceding or following chunk visibly changes the interval.
    decoder = MiniMaxH3VideoVAE(encoder=False, decoder=False)
    decoder.vae_ratio = 1
    decoder.decoder = SimpleNamespace(out_channels=3)
    decoder._adaptive_decode = lambda z: z.repeat_interleave(4, dim=2) + z[:, :, :1]
    decoder._finalize_pixels = lambda frames: frames
    vae.first_stage_model = decoder
    history = torch.arange(32.0).view(1, 1, 32, 1, 1).expand(1, 3, 32, 4, 8)
    decoded_lengths = []

    def decode_chunks(latent):
        decoded_lengths.append(latent.shape[2])
        return decoder.decode_temporal(latent)[0].movedim(0, -1)

    vae.decode = decode_chunks
    all_frames = decode_chunks(history)
    for start in (20, 25):  # Last 22 delivered frames with and without the 17-frame drop.
        encode_masked_prefix(history[:, :, start : start + 7], vae, {"samples": [history, sound]}, 2, 4)
        first_frame = start // 5 * 17
        torch.testing.assert_close(vae.encoded_frames[-1][:, 0, 0], all_frames[first_frame : first_frame + 22, 0, 0])
    assert decoded_lengths == [32, 17, 12]

    # Learn a channel transfer only from the overlap and verify the unseen body.
    # Cross-channel mixing prevents a channel-mean-only correction from passing.
    generator = torch.Generator().manual_seed(31)
    truth = torch.randn((1, 24, 12, 4, 8), generator=generator)
    original_truth = truth.clone()
    lifted = 0.7 * truth + 0.12 * truth.roll(1, dims=1) + torch.linspace(-0.3, 0.3, 24).view(1, 24, 1, 1, 1)
    original = lifted.clone()
    anchors = [{"resolved_frame_index": offset, "latent": truth[:, :, i : i + 1]} for i, offset in enumerate(offsets)]
    conditioning = [(None, {"minimax_keyframes": anchors})]
    corrected = calibrate_motion_lift(lifted, conditioning, 22)
    for region in (slice(0, 7), slice(7, None)):
        before = (lifted[:, :, region] - truth[:, :, region]).square().mean()
        after = (corrected[:, :, region] - truth[:, :, region]).square().mean()
        assert after < before * 0.01
    torch.testing.assert_close(lifted, original, rtol=0, atol=0)
    torch.testing.assert_close(truth, original_truth, rtol=0, atol=0)
    torch.testing.assert_close(torch.cat([anchor["latent"] for anchor in anchors], dim=2), truth[:, :, :7], rtol=0, atol=0)
    torch.testing.assert_close(calibrate_motion_lift(lifted, conditioning * 2, 22), corrected)
    torch.testing.assert_close(calibrate_motion_lift(truth, conditioning, 22), truth, rtol=0, atol=0)
    assert calibrate_motion_lift(lifted, conditioning, 0) is lifted
    assert calibrate_motion_lift(lifted, [(None, {})], 22) is lifted

    # Scheduled conditionings with conflicting histories cannot define one color map.
    conflicting = [(None, {"minimax_keyframes": [{**anchor, "latent": anchor["latent"] + 1} for anchor in anchors]})]
    caplog.clear()
    with caplog.at_level("WARNING"):
        ambiguous = calibrate_motion_lift(lifted, conditioning + conflicting, 22)
    assert ambiguous is lifted and any(record.levelname == "WARNING" for record in caplog.records)
    for bad_reference in (False, True):
        broken = lifted.clone()
        bad_cond = conditioning
        if bad_reference:
            bad_keys = [{**anchor, "latent": anchor["latent"].clone()} for anchor in anchors]
            bad_keys[0]["latent"][0, 0, 0, 0, 0] = float("nan")
            bad_cond = [(None, {"minimax_keyframes": bad_keys})]
        else:
            broken[0, 0, 0, 0, 0] = float("inf")
        with pytest.raises(ValueError, match="non-finite"):
            calibrate_motion_lift(broken, bad_cond, 22)
    constant = torch.full_like(lifted, 3)
    torch.testing.assert_close(calibrate_motion_lift(constant, conditioning, 22), constant, rtol=0, atol=0)
    constant_anchors = [(None, {"minimax_keyframes": [{**anchor, "latent": torch.ones_like(anchor["latent"])} for anchor in anchors]})]
    torch.testing.assert_close(calibrate_motion_lift(lifted, constant_anchors, 22), lifted, rtol=0, atol=0)


def check_masked_audio_video(monkeypatch: pytest.MonkeyPatch, sample: Callable[..., Any]):
    video = torch.linspace(-1, 1, 3 * 2 * 4 * 8).reshape(1, 3, 2, 4, 8)
    audio = torch.linspace(-1, 1, 4 * 2 * 8).reshape(1, 4, 2, 8)
    samples = NestedTensor([video, audio])
    video_mask = torch.ones_like(video)
    video_mask[:, :, 0] = 0
    release = torch.tensor([0, 0, 0.0001, 0.2, 0.6, 0.9, 1, 1]).expand_as(audio).clone()
    masks = NestedTensor([video_mask, release])
    model = patcher(0.25)
    # H3 carries the audio stream in different units inside the sampler.
    model.model.model_sampling.shift = model.model.model_sampling.audio_scale = 2.0
    model.model.model_sampling.audio_shift = 1.0
    schedule = torch.tensor([1.0, 0.75, 0.5, 0.25, 0.0])
    sampler = comfy.samplers.sampler_object("euler")
    grids = []

    def record(inner, shapes, packed_mask, _state, _prediction):
        # These are the two mask conditions the actual H3 model passes to its transformer.
        conditions = inner._denoise_mask_values(packed_mask, shapes)
        grids.append(conditions["denoise_mask"].shape[-2:])
        torch.testing.assert_close(conditions["denoise_mask"][:, :, 0], torch.zeros_like(conditions["denoise_mask"][:, :, 0]))
        torch.testing.assert_close(conditions["audio_denoise_mask"], torch.ceil(release[:, :1] * 256) / 256)

    def outer_sample(*args, **kwargs):
        return cpu_euler(*args, **kwargs, record=record)

    with monkeypatch.context() as patch:
        patch.setattr(comfy.samplers.CFGGuider, "outer_sample", outer_sample)
        patch.setattr(latent_preview, "prepare_callback", lambda *_args: lambda *_values: None)
        result = sample(
            model=model,
            conditioning=[(None, {})],
            vae=VideoVae(),
            latent_image={"samples": samples, "noise_mask": masks},
            sampler=sampler,
            sigmas=schedule,
            seed=43,
            transition_step=2,
            lowres_scale=0.5,
            rho=1.0,
            w_min=1.0,
            w_max=1.0,
            upscaler_model="none",
            trim_frames=22,
        )[0]
        assert grids == [(2, 4)] * 2 + [(4, 8)] * 2
        output_video, output_audio = result["samples"].unbind()
        torch.testing.assert_close(output_video[:, :, 0], video[:, :, 0])
        torch.testing.assert_close(output_audio[..., :2], audio[..., :2])

        # Audio has no resolution transition. With the same initial noise and an
        # independent audio prediction it must match an uninterrupted native Euler run,
        # including every fraction of the handoff, even with H3's audio scaling.
        low_noise = comfy.sample.prepare_noise(NestedTensor([video[..., ::2, ::2], audio]), 43)
        noise = NestedTensor([torch.zeros_like(video), low_noise.unbind()[1]])
        stock = Guider_Basic(model)
        stock.set_conds([(None, {})])
        reference = stock.sample(noise, samples, sampler, schedule, denoise_mask=masks, disable_pbar=True, seed=43)
        torch.testing.assert_close(output_audio, reference.unbind()[1])
        assert masks.unbind()[0] is video_mask and masks.unbind()[1] is release


def check_motion_calibration_sampling(monkeypatch: pytest.MonkeyPatch):
    """The real transition calibrates before re-noising and preserves audio Euler."""
    generator = torch.Generator().manual_seed(63)
    truth = torch.randn((1, 24, 12, 4, 8), generator=generator)
    lifted = 0.7 * truth + 0.12 * truth.roll(1, dims=1) + 0.25
    offsets = [0, 1, 5, 9, 13, 17, 18]
    conditioning = [
        (
            None,
            {"minimax_keyframes": [{"resolved_frame_index": offset, "latent": truth[:, :, i : i + 1]} for i, offset in enumerate(offsets)]},
        )
    ]
    audio = torch.linspace(-1, 1, 10).reshape(1, 1, 2, 5)
    video = torch.zeros_like(truth)
    schedule = torch.tensor([1.0, 0.75, 0.5, 0.25, 0.0])
    evaluations = []

    def record(_model, shapes, _mask, state, prediction):
        evaluations.append((comfy.utils.unpack_latents(state, shapes), comfy.utils.unpack_latents(prediction, shapes)))

    with monkeypatch.context() as patch:

        def outer_sample(*args, **kwargs):
            return cpu_euler(*args, **kwargs, record=record)

        patch.setattr(comfy.samplers.CFGGuider, "outer_sample", outer_sample)
        patch.setattr(latent_preview, "prepare_callback", lambda *_args: lambda *_values: None)
        # Guide preparation and learned upscaling have their own scenarios. Here
        # supply a known drift so this scenario isolates the actual transition.
        patch.setattr(selflift_sampling, "prepare_keyframes", lambda *args, **kwargs: conditioning)
        patch.setattr(selflift_sampling, "paired_lifts", lambda *args, **kwargs: (lifted.clone(), None))
        for scale, masked in ((0.5, False), (1.0, False), (0.5, True)):
            evaluations.clear()
            latent = {"samples": NestedTensor([video, audio])}
            keep = torch.zeros_like(video, dtype=torch.bool)
            if masked:
                mask = torch.ones(1, 4, 8)
                mask[:, :, :2] = 0
                latent["noise_mask"] = mask
                keep = (mask == 0).expand_as(video)
            h3.ArisuMiniMaxH3SelfLiftProgressiveSampler.execute(
                model=patcher(0.1),
                model_hires=patcher(0.2),
                conditioning=conditioning,
                vae=VideoVae(),
                latent_image=latent,
                sampler=comfy.samplers.sampler_object("euler"),
                sigmas=schedule,
                seed=17,
                transition_step=2,
                lowres_scale=scale,
                rho=0.5,
                w_min=0.0,
                w_max=0.0,
                upscaler_model="none",
                trim_frames=22,
            )
            assert len(evaluations) == 4
            (low_state, low_prediction), (high_state, _) = evaluations[1:3]
            noise = comfy.sample.prepare_noise(video, 18)
            resumed_lift = (high_state[0] - 0.5 * noise) / 0.5
            if scale < 1 and not masked:
                for region in (slice(0, 7), slice(7, None)):
                    assert (resumed_lift[:, :, region] - truth[:, :, region]).square().mean() < (
                        lifted[:, :, region] - truth[:, :, region]
                    ).square().mean() * 0.01
            else:
                torch.testing.assert_close(resumed_lift, torch.where(keep, video, lifted), rtol=1e-5, atol=1e-6)
            torch.testing.assert_close(high_state[1], low_prediction[1] + (low_state[1] - low_prediction[1]) * (0.5 / 0.75))

        # A masked hold supplies the known picture through the latent, with no pinned keyframes.
        # Give the learned lift a channel cast and reduced contrast. Recover the unseen
        # body's fine texture and changing levels before the first high Euler update.
        held_steps = 7
        truth = truth.clone()
        truth[:, :, held_steps:] += torch.linspace(-0.5, 0.5, truth.shape[2] - held_steps).view(1, 1, -1, 1, 1)
        truth[:, 0, :held_steps] = 0.5  # The hold gives this channel no contrast information.
        truth[:, 2, :held_steps] *= 0.001
        source = torch.zeros_like(truth)
        source[:, :, :held_steps] = truth[:, :, :held_steps]
        video_mask = torch.ones_like(source)
        video_mask[:, :, :held_steps] = 0
        joint = {"samples": NestedTensor([source, audio]), "noise_mask": NestedTensor([video_mask, torch.ones_like(audio)])}
        cast = torch.linspace(-0.4, 0.3, 24).view(1, 24, 1, 1, 1)
        contrast = torch.linspace(1.0, 0.7, 24).view_as(cast)
        contrast[:, :3] = 1
        lifted = truth * contrast + cast
        # Two unreliable contrast estimates in the hold must leave the body's texture intact.
        for channel, ratio in ((1, 0.001), (2, 1000)):
            region = truth[:, channel, :held_steps].double()
            mean = region.mean()
            lifted[:, channel, :held_steps] = mean + (region - mean) * ratio + cast[:, channel]
        patch.setattr(selflift_sampling, "prepare_keyframes", lambda cond, *_: cond)
        patch.setattr(selflift_sampling, "encode_masked_prefix", lambda prefix, *_: (prefix[..., ::2, ::2], None))
        patch.setattr(selflift_sampling, "paired_lifts", lambda *args, **kwargs: (lifted, None))
        evaluations.clear()
        result = h3.ArisuMiniMaxH3SelfLiftProgressiveSampler.execute(
            model=patcher(0.1),
            conditioning=[(None, {})],
            vae=VideoVae(),
            latent_image=joint,
            sampler=comfy.samplers.sampler_object("euler"),
            sigmas=schedule,
            seed=17,
            transition_step=2,
            lowres_scale=0.5,
            rho=0.0,
            w_min=0.5,
            w_max=1.0,
            upscaler_model="test.safetensors",
            trim_frames=22,
        )[0]
        assert len(evaluations) == 4
        high_video = evaluations[2][0][0]
        recovered = (high_video - 0.5 * comfy.sample.prepare_noise(video, 18)) / 0.5
        torch.testing.assert_close(recovered[:, :, held_steps:], truth[:, :, held_steps:], rtol=1e-5, atol=2e-6)
        torch.testing.assert_close(result["samples"].unbind()[0][:, :, :held_steps], source[:, :, :held_steps])

    # Move a chart of 64 equal-area patches to new positions in every free step.
    # Independent, equal-variance color planes keep their marginal statistics even when mixed.
    cells = torch.randn(64, 24, generator=generator)
    colors = torch.linalg.qr(cells - cells.mean(0)).Q.T * 8
    chart = colors.reshape(24, 8, 8).repeat_interleave(6, -2).repeat_interleave(6, -1)
    moving = torch.stack([chart.roll((t, 2 * t), dims=(-2, -1)) for t in range(12)], dim=1).unsqueeze(0)
    even, odd = moving[:, ::2], moving[:, 1::2]
    mixed = torch.stack((0.96 * even - 0.28 * odd, 0.28 * even + 0.96 * odd), dim=2).flatten(1, 2)
    torch.testing.assert_close(mixed.mean((-2, -1)), moving.mean((-2, -1)))
    torch.testing.assert_close(mixed.std((-2, -1)), moving.std((-2, -1)))
    prefix, body = moving[:, :, :held_steps], moving[:, :, held_steps:]

    # Flat pictures can still anchor a mean. Even a reversed lighting change across the hold
    # supplies no evidence about the colors of textures that first appear in the body.
    levels = torch.arange(held_steps, dtype=mixed.dtype).view(1, 1, -1, 1, 1)
    for flat_prefix in (torch.zeros_like(prefix), levels.expand_as(prefix)):
        flat = torch.cat((flat_prefix, mixed[:, :, held_steps:]), dim=2)
        flat_match = match_masked_lift(flat, flat_prefix.flip((2,)) + 0.25)
        torch.testing.assert_close(flat_match[:, :, held_steps:], flat[:, :, held_steps:] + 0.25)

    # Shuffling the patches anew in each held picture keeps every color and its frequency
    # but destroys their correspondence. Keep the moving body's original colors in this case.
    shuffled = torch.stack([colors[:, torch.randperm(64, generator=generator)] for _ in range(held_steps)], dim=1)
    shuffled = shuffled.reshape_as(prefix[..., ::6, ::6]).repeat_interleave(6, -2).repeat_interleave(6, -1)
    torch.testing.assert_close(match_masked_lift(moving, shuffled)[:, :, held_steps:], body)

    # Alternate the sign of an independent ink color within each patch, so each pixel pair
    # retains its base color. Mix only the fine strokes in the learned lift.
    ink = torch.randn(24, 8, 8, generator=generator).repeat_interleave(6, -2).repeat_interleave(6, -1)
    ink *= torch.tensor([0.65, -0.65]).repeat(chart.shape[-1] // 2)
    strokes = torch.stack([ink.roll((t, 2 * t), dims=(-2, -1)) for t in range(moving.shape[2])], dim=1).unsqueeze(0)
    stroke_cast = moving + 0.8 * strokes + 0.2 * strokes.roll(1, dims=1)
    for label, source, target in (("patch colors", mixed, moving), ("fine strokes", stroke_cast, moving + strokes)):
        matched = match_masked_lift(source, target[:, :, :held_steps])
        body = target[:, :, held_steps:]
        before = (source[:, :, held_steps:] - body).square().mean((1, 3, 4))
        after = (matched[:, :, held_steps:] - body).square().mean((1, 3, 4))
        assert (after < 0.5 * before).all(), label


def check_motion_context_tiles():
    width = 13
    video = torch.arange(width, dtype=torch.float32).expand(1, 2, 3, 4, width).clone()
    audio = torch.linspace(-1, 1, 12).reshape(1, 1, 2, 6)
    context = torch.zeros(1, 2, 8)
    anchor = video[:, :, :1] + 10
    guide_audio, pinned_audio = audio[..., :2], audio[..., -3:]
    keyframes = [
        {"resolved_frame_index": 3, "latent": anchor, "audio_latent": guide_audio},
        {"resolved_frame_index": -2.4, "audio_latent": pinned_audio},
    ]
    ref_video, ref_audio = anchor[..., :2, :4], audio[..., :1]
    refs = [
        {
            "kind": "video_audio",
            "latent": ref_video,
            "latent_t": 1,
            "latent_h": 2,
            "latent_w": 4,
            "audio_latent": ref_audio,
            "ref_audio_t": 1,
        }
    ]
    full_layout = PackedLayout(2, 3, 4, 14, 6, keyframes=keyframes, refs=refs)
    payload = {
        "layout": full_layout,
        "keyframes": keyframes,
        "refs": refs,
        "cond_video_latents": [anchor, ref_video],
        "cond_audio_latents": [guide_audio, pinned_audio, ref_audio],
    }
    # Only the visual anchor shrinks with a tile. Audio guides and references still
    # need their full allocation, including keyframes that carry both modalities.
    elements = selflift_tiling._condition_elements({"minimax_keyframes": keyframes, "minimax_refs": refs}, 4, 8, 2)
    assert elements == 2 * 4 * 8 + guide_audio.numel() + pinned_audio.numel() + ref_video.numel() + ref_audio.numel()
    video_mask = torch.linspace(0, 1, width).expand(1, 1, 3, 4, width)
    sound_mask = torch.linspace(0, 1, 6).expand_as(audio)

    def predict(
        streams: Sequence[torch.Tensor],
        _time: torch.Tensor,
        _context: torch.Tensor,
        _options: Dict[str, Any],
        minimax_payload: Dict[str, Any],
        denoise_mask: torch.Tensor,
        audio_denoise_mask: torch.Tensor,
    ) -> List[torch.Tensor]:
        tile, sound = streams
        start = int(tile[0, 0, 0, 0, 0])
        end = start + tile.shape[-1]
        torch.testing.assert_close(denoise_mask, video_mask[..., start:end])
        assert audio_denoise_mask is sound_mask
        if tile.shape == video.shape:
            assert minimax_payload is payload
        else:
            visual, ref = minimax_payload["cond_video_latents"]
            torch.testing.assert_close(visual[..., : end - start], anchor[..., start:end])
            assert ref is ref_video
            for actual, expected in zip(minimax_payload["cond_audio_latents"], (guide_audio, pinned_audio, ref_audio), strict=True):
                torch.testing.assert_close(actual, expected)
            layout = minimax_payload["layout"]
            for (a, b, kind), (fa, fb, full_kind) in zip(layout.segments, full_layout.segments, strict=True):
                assert kind == full_kind
                expected = full_layout.position_ids[fa:fb]
                if kind in ("cond", "video"):
                    expected = expected.reshape(-1, 2, 7, 3)[:, :, start // 2 : (end + 1) // 2].reshape(-1, 3)
                torch.testing.assert_close(layout.position_ids[a:b], expected)
        torch.testing.assert_close(sound, audio)
        return [tile + start, sound + start]

    args = (predict, [video, audio], torch.tensor(0.5), context, {})
    options = {"minimax_payload": payload, "denoise_mask": video_mask, "audio_denoise_mask": sound_mask}
    single_video, single_audio = selflift_tiling._tiled_forward(*args, **options, n_tiles=1)
    torch.testing.assert_close(single_video, video)
    torch.testing.assert_close(single_audio, audio)
    joined_video, joined_audio = selflift_tiling._tiled_forward(*args, **options, n_tiles=2)
    # The tiles span [0, 8) and [4, 13). The four shared cells feather the
    # second prediction in; the unmatched right edge belongs entirely to it.
    offset = torch.tensor([0, 0, 0, 0, 0.5, 1.5, 2.5, 3.5, 4, 4, 4, 4, 4])
    torch.testing.assert_close(joined_video, video + offset)
    torch.testing.assert_close(joined_audio, audio + offset.mean())


@torch.inference_mode()
def check_native_learned_lift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A saved H3 checkpoint produces the native result over the old 32-latent boundary."""
    name = "tiny-h3.pth"
    device = torch.device("cpu")
    generator = torch.Generator().manual_seed(17)
    video = torch.randn(1, 24, 37, 2, 2, generator=generator)
    with monkeypatch.context() as patch:
        patch.setitem(folder_paths.folder_names_and_paths, "latent_upscale_models", ([str(tmp_path)], {".pth"}))
        patch.setattr(folder_paths, "filename_list_cache", {})
        patch.setattr(selflift_upscaler, "_model_cache", {})
        # Older H3 installations still load the pack and run the pixel lift.
        try:
            from comfy.ldm.minimax.latent_upscaler import MiniMaxH3LatentUpscaler
        except ImportError:
            with pytest.raises(RuntimeError, match="native MiniMax H3"):
                selflift_upscaler.learned_latent_lift(video, (4, 4), name, device)
            return

        reference = MiniMaxH3LatentUpscaler(
            channels=32, in_blocks=1, out_blocks=1, dtype=torch.float32, operations=comfy.ops.disable_weight_init
        )
        for weight in reference.parameters():
            weight.uniform_(-0.2, 0.2, generator=generator)
        weights = {f"upscaler.{key}": value for key, value in reference.state_dict().items()}
        weights["upscaler.conv_out.bias"] = weights["upscaler.conv_out.bias"].double()
        torch.save({"model": weights}, tmp_path / name)
        expected = reference(video, (37, 4, 4))
        actual = selflift_upscaler.learned_latent_lift(video, (4, 4), name, device, force_unload=True)
        torch.testing.assert_close(actual.cpu(), expected)
        unchanged = selflift_upscaler.learned_latent_lift(video, (2, 2), name, device)
        torch.testing.assert_close(unchanged.cpu(), video, rtol=0, atol=0)
