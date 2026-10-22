import importlib.util
import json
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "cine_timeline_keyframe_tests"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package
for name in ("core", "keyframe_node"):
    spec = importlib.util.spec_from_file_location(f"{PACKAGE}.{name}", ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
nodes = sys.modules[f"{PACKAGE}.keyframe_node"]


def test_keyframe_neutralizes_bare_and_bracketed_provider_labels():
    text = "Picture 1 at frame 0; <Picture 2> at frame 119; Image #3; <Subject 4>"
    result = nodes._neutralize_keyframe_media_tags(text)
    assert result == "关键帧图像1 at frame 0; 关键帧图像2 at frame 119; 关键帧图像3; 关键帧图像4"


def test_unknown_render_target_does_not_generate_first_segment():
    try:
        nodes.CineTimelineKeyframePlan().build(
            object(), timeline_state=nodes.DEFAULT_KEYFRAME_TIMELINE,
            render_target_shot_id="SEGMENT_MISSING",
        )
    except nodes.TimelineValidationError as exc:
        assert "target does not exist" in str(exc)
    else:
        raise AssertionError("missing target must not fall back to the first segment")


def test_default_keyframe_segment_compiles_first_and_last():
    data = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
    data["references"] = [
        {"reference_id": "FIRST", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 0},
        {"reference_id": "LAST", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 119},
    ]
    plan = nodes.compile_keyframe_timeline(json.dumps(data))
    assert plan["frame_count"] == 120
    assert [(x["role"], x["local_frame"]) for x in plan["guides"]] == [("first", 0), ("last", 119)]


def test_middle_keyframe_is_compiled_to_local_guide():
    data = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
    data["references"] = [
        {"reference_id": "FIRST", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 0},
        {"reference_id": "MID", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 48, "asset_id": "mid.png"},
        {"reference_id": "LAST", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 119},
    ]
    plan = nodes.compile_keyframe_timeline(json.dumps(data))
    assert plan["guides"][1]["role"] == "guide"
    assert plan["guides"][1]["local_frame"] == 48


def test_rejects_keyframes_without_boundary_anchors():
    data = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
    data["references"] = [
        {"reference_id": "FIRST", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 5},
        {"reference_id": "LAST", "media_type": "image", "scope": "shot", "shot_id": "SEGMENT_001", "keyframe_frame": 119},
    ]
    try:
        nodes.compile_keyframe_timeline(json.dumps(data))
    except nodes.TimelineValidationError as exc:
        assert "segment start" in str(exc)
    else:
        raise AssertionError("missing first-frame anchor must fail")


def test_targeted_video_extension_uses_editor_active_latent():
    connected = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
    editor = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
    first = editor["shots"][0]
    first["metadata"]["render"] = {
        "status": "generated",
        "active_version": "V1",
        "versions": [{
            "version_id": "V1",
            "latent_path": r"G:\output\segment_1.safetensors",
            "latent_sha256": "a" * 64,
        }],
    }
    editor["shots"].append({
        "shot_id": "SEGMENT_002",
        "start_frame": 120,
        "end_frame": 240,
        "local_prompt": "continue",
        "camera": "",
        "transition": "motion_context",
        "metadata": {"postprocess_mode": "rtx_vsr"},
    })
    editor["total_frames"] = 240
    editor["references"] = [
        {"reference_id": str(frame), "scope": "shot", "shot_id": "SEGMENT_002",
         "media_type": "image", "keyframe_frame": frame, "asset_id": "scene.png"}
        for frame in (120, 180, 239)
    ]

    result = nodes.CineTimelineKeyframePlan().build(
        object(), json.dumps(connected), json.dumps(editor), "SEGMENT_002", "RUN2"
    )
    extension = json.loads(result[4])
    assert extension["enabled"] is True
    assert extension["source_shot_id"] == "SEGMENT_001"
    assert extension["source_version_id"] == "V1"
    assert extension["source_latent_path"] == r"G:\output\segment_1.safetensors"
    assert extension["source_latent_sha256"] == "a" * 64
    guides = json.loads(result[5])["guides"]
    assert [g["global_frame"] for g in guides] == [120, 180, 239]
    assert [g["local_frame"] for g in guides] == [22, 82, 141]
    assert json.loads(result[5])["context_frame_offset"] == 22


def test_legacy_postprocess_mode_cannot_reenable_second_pass():
    for mode in ("single_pass", "hq_latent", "rtx_vsr"):
        data = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
        data["shots"][0]["metadata"]["postprocess_mode"] = mode
        result = nodes.CineTimelineKeyframePlan().build(
            object(), timeline_state=json.dumps(data)
        )
        assert result[3] is False
        assert result[6] is False


def test_editor_metadata_target_selects_second_segment_when_optional_input_is_empty():
    timeline = json.loads(nodes.DEFAULT_KEYFRAME_TIMELINE)
    timeline["total_frames"] = 240
    timeline["shots"].append({
        "shot_id": "SEGMENT_002", "start_frame": 120, "end_frame": 240,
        "local_prompt": "A fully clothed adult walks beside the lake.",
        "transition": "cut", "metadata": {},
    })
    timeline["metadata"] = {
        "mode": "keyframe", "render_target_shot_id": "SEGMENT_002", "render_run_id": "RUN_META"
    }
    model = object()
    result = nodes.CineTimelineKeyframePlan().build(model, timeline_state=json.dumps(timeline))
    extension = json.loads(result[4])
    assert json.loads(result[5])["segment_id"] == "SEGMENT_002"
    assert extension["shot_id"] == "SEGMENT_002"
    assert extension["render_run_id"] == "RUN_META"
