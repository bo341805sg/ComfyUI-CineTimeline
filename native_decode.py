"""Stable CineTimeline AV ports backed by ComfyUI's native VAE decoders."""
from __future__ import annotations

import importlib


class CineH3AVDecode:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"av_latent": ("LATENT",), "video_vae": ("VAE",),
                             "audio_vae": ("VAE",)}}

    RETURN_TYPES = ("IMAGE", "AUDIO", "LATENT", "LATENT")
    RETURN_NAMES = ("frames", "generated_audio", "video_latent", "audio_latent")
    FUNCTION = "decode"
    CATEGORY = "CineTimeline/internal"

    def decode(self, av_latent, video_vae, audio_vae):
        samples = av_latent["samples"]
        if not getattr(samples, "is_nested", False):
            raise ValueError("CineH3AVDecode requires a joint H3 audio/video latent")
        parts = samples.unbind()
        if len(parts) != 2 or parts[0].ndim != 5 or parts[0].shape[1] != 24:
            raise ValueError("CineH3AVDecode requires H3 video and audio streams")
        video_latent, audio_latent = av_latent.copy(), av_latent.copy()
        video_latent["samples"], audio_latent["samples"] = parts
        masks = av_latent.get("noise_mask")
        if masks is not None:
            if not getattr(masks, "is_nested", False):
                raise ValueError("H3 audio/video noise masks must be paired")
            video_latent["noise_mask"], audio_latent["noise_mask"] = masks.unbind()
        nodes = importlib.import_module("nodes")
        audio_nodes = importlib.import_module("comfy_extras.nodes_audio")
        frames = nodes.VAEDecode().decode(video_vae, video_latent)[0]
        audio = audio_nodes.VAEDecodeAudio.execute(audio_vae, audio_latent).result[0]
        return frames, audio, video_latent, audio_latent


NODE_CLASS_MAPPINGS = {"CineH3AVDecode": CineH3AVDecode}
NODE_DISPLAY_NAME_MAPPINGS = {"CineH3AVDecode": "CineTimeline · H3 原生音视频解码"}
