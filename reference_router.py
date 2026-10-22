from __future__ import annotations

import importlib
import json
import re


def _load_image(asset_id):
    nodes = importlib.import_module("nodes")
    return nodes.LoadImage().load_image(asset_id)[0]


def _load_video(asset_id):
    module = importlib.import_module("comfy_extras.nodes_video")
    video = module.LoadVideo.execute(asset_id).result[0]
    components = video.get_components()
    return components.images, components.audio


def _load_audio(asset_id):
    module = importlib.import_module("comfy_extras.nodes_audio")
    return module.LoadAudio.execute(asset_id).result[0]


def _native_nodes():
    return importlib.import_module("comfy_extras.nodes_minimax_h3")


def _build_native_conditioning(clip, video_vae, audio_vae, prompt, width, height, length,
                               first_frame, last_frame, refs, ref_videos,
                               ref_video_audios, ref_audios):
    """Compose native H3 references and exact guides without a provider plugin."""
    if width <= 0 or height <= 0 or width % 16 or height % 16 or length < 5:
        raise ValueError("H3 requires positive 16-pixel canvas multiples and at least 5 frames")
    if len(refs) > 9 or len(ref_videos) > 3 or len(ref_audios) > 3:
        raise ValueError("H3 reference limits are 9 pictures, 3 videos and 3 standalone audios")
    native = _native_nodes()
    # Keyframes precede ordinary pictures in the text presentation, but must
    # remain exact-time guides rather than ordinary DiT reference blocks.
    guides = []
    if first_frame is not None:
        guides.append((0, native._resize(first_frame[:1], width, height, "disabled")))
    if last_frame is not None:
        guides.append((-1, native._resize(last_frame[:1], width, height, "center")))
    ordered_images = [image for _, image in guides] + list(refs.values())
    counts = {"Picture": len(ordered_images), "Video": len(ref_videos),
              "Audio": len(ref_video_audios) + len(ref_audios)}
    def normalize_tag(match):
        family = match.group(1).title()
        family = "Picture" if family == "Image" else family
        ordinal = int(match.group(2))
        if not 1 <= ordinal <= counts[family]:
            raise ValueError(f"<{family} {ordinal}> is not connected; available count is {counts[family]}")
        return f"<{family} {ordinal}>"
    prompt = re.sub(r"<\s*(Picture|Image|Video|Audio)\s*(\d+)\s*>", normalize_tag,
                    prompt or "", flags=re.IGNORECASE)
    if refs or ref_videos or ref_audios:
        result = native.MiniMaxH3ReferenceToVideo.execute(
            clip=clip, prompt=prompt, width=width, height=height, length=length,
            ref_image_size="match", vae=video_vae, audio_vae=audio_vae,
            ref_images={f"ref_image_{i + 1}": image for i, image in enumerate(ordered_images)},
            ref_videos=ref_videos, ref_video_audios=ref_video_audios, ref_audios=ref_audios)
        positive, latent = result.result
        if guides:
            # Native ReferenceToVideo encodes image blocks in presentation order.
            positive = [[embedding, {**metadata,
                         "minimax_refs": list(metadata.get("minimax_refs", []))[len(guides):]}]
                        for embedding, metadata in positive]
            for frame_idx, image in guides:
                positive = native.MiniMaxH3AddGuide.execute(
                    positive=positive, latent=latent, frame_idx=frame_idx,
                    vae=video_vae, image=image).result[0]
    else:
        positive, latent = native.MiniMaxH3ImageToVideo.execute(
            clip=clip, vae=video_vae, prompt=prompt, width=width, height=height,
            length=length, first_frame=first_frame, last_frame=last_frame).result
    frame_count = native.align_frame_count(length)
    positive = [[embedding, {**metadata, "minimax_frame_count": frame_count}]
                for embedding, metadata in positive]
    media_map = {"pictures": {str(i + 1): f"picture{i + 1}" for i in range(counts["Picture"])},
                 "videos": {str(i + 1): name for i, name in enumerate(ref_videos)},
                 "audios": {str(i + 1): name for i, name in enumerate(
                     [*ref_video_audios, *ref_audios])}, "source_audio_ordinal": None}
    return (positive, latent, None, prompt, json.dumps(media_map, ensure_ascii=False),
            f"backend=native_h3\nframes={frame_count}\ncanvas={width}x{height}")


class CineTimelineH3ReferenceConditioning:
    """Load and route the current segment's image, video, and audio references."""

    @classmethod
    def INPUT_TYPES(cls):
        optional = {
            f"image{index}": ("IMAGE",) for index in range(1, 10)
        }
        return {
            "required": {
                "clip": ("CLIP",),
                "video_vae": ("VAE",),
                "audio_vae": ("VAE",),
                "prompt": ("STRING", {"multiline": True}),
                "width": ("INT", {"default": 864, "min": 32, "max": 16384, "step": 32}),
                "height": ("INT", {"default": 480, "min": 32, "max": 16384, "step": 32}),
                "length": ("INT", {"default": 124, "min": 5, "max": 3600}),
                "reference_plan_json": ("STRING", {"forceInput": True}),
            },
            "optional": optional,
        }

    RETURN_TYPES = ("CONDITIONING", "LATENT", "AUDIO", "STRING", "STRING", "STRING")
    RETURN_NAMES = (
        "positive", "av_latent", "mux_audio", "conditioned_prompt",
        "media_map_json", "report",
    )
    FUNCTION = "build"
    CATEGORY = "CineTimeline/internal"

    def build(self, clip, video_vae, audio_vae, prompt, width, height, length,
              reference_plan_json, **images):
        try:
            plan = json.loads(reference_plan_json or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError("CineTimeline reference plan is invalid JSON") from exc
        slots = [int(value) for value in plan.get("image_slots", [])]
        refs = {}
        for ordinal, slot in enumerate(slots, 1):
            image = images.get(f"image{slot}")
            if image is None:
                raise ValueError(
                    f"CineTimeline segment requests image{slot}, but that workflow input is not connected"
                )
            refs[f"ref_image_{ordinal}"] = image
        first_frame = None
        last_frame = None
        ref_videos = {}
        ref_video_audios = {}
        ref_audios = {}
        report_media = []
        for entry in plan.get("media", []):
            media_type = str(entry.get("media_type", ""))
            reference_type = str(entry.get("reference_type", ""))
            asset_id = str(entry.get("asset_id", "") or "").strip()
            ordinal = int(entry.get("ordinal", 0))
            if not asset_id or ordinal < 1:
                raise ValueError("CineTimeline reference plan has an invalid media entry")
            if media_type == "image":
                image = _load_image(asset_id)
                if reference_type == "first_frame":
                    if first_frame is not None:
                        raise ValueError("CineTimeline segment has more than one first-frame reference")
                    first_frame = image
                elif reference_type == "last_frame":
                    if last_frame is not None:
                        raise ValueError("CineTimeline segment has more than one last-frame reference")
                    last_frame = image
                else:
                    refs[f"ref_image_{ordinal}"] = image
            elif media_type == "video":
                frames, soundtrack = _load_video(asset_id)
                ref_videos[f"ref_video_{ordinal}"] = frames
                if soundtrack is not None:
                    ref_video_audios[f"ref_video_audio_{ordinal}"] = soundtrack
            elif media_type == "audio":
                ref_audios[f"ref_audio_{ordinal}"] = _load_audio(asset_id)
            else:
                raise ValueError(f"Unsupported CineTimeline reference media type: {media_type}")
            report_media.append(f"{media_type}{ordinal}={asset_id}")
        # Sort numeric suffixes rather than lexicographic keys; soundtrack keys
        # retain video ordinals so the native node pairs them correctly.
        order = lambda items: dict(sorted(items.items(), key=lambda item: int(item[0].rsplit("_", 1)[-1])))
        result = _build_native_conditioning(
            clip, video_vae, audio_vae, prompt, int(width), int(height), int(length),
            first_frame, last_frame, order(refs), order(ref_videos),
            order(ref_video_audios), order(ref_audios),
        )
        values = list(result)
        if len(values) >= 6:
            route_report = {
                "schema": "cine_reference_route_report",
                "images": len(refs) + int(first_frame is not None) + int(last_frame is not None),
                "videos": len(ref_videos),
                "video_soundtracks": len(ref_video_audios),
                "audios": len(ref_audios),
                "loaded_media": report_media,
            }
            existing = str(values[5] or "").strip()
            serialized = json.dumps(route_report, ensure_ascii=False, separators=(",", ":"))
            values[5] = f"{existing}\n{serialized}" if existing else serialized
        return tuple(values)


NODE_CLASS_MAPPINGS = {
    "CineTimelineH3ReferenceConditioning": CineTimelineH3ReferenceConditioning,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "CineTimelineH3ReferenceConditioning": "CineTimeline · H3 分段参考路由",
}
