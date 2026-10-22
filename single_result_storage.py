"""Atomic single-result storage for CineTimeline-owned segment videos."""
import hashlib
import json
import os
import re
import uuid
import logging
from pathlib import Path


def segment_target(output, storage_id, shot_id, extension='mp4'):
    if not re.fullmatch(r'[a-f0-9]{32}', str(storage_id)) or not str(shot_id).strip():
        raise ValueError('Invalid single-result timeline/segment identity')
    if not re.fullmatch(r'[a-zA-Z0-9]{1,8}', extension):
        raise ValueError('Invalid video extension')
    root = Path(output).resolve()
    path = root / 'CineTimeline' / 'Segments' / storage_id / (hashlib.sha256(str(shot_id).encode()).hexdigest()[:24]+'.'+extension)
    if not path.resolve().is_relative_to(root):
        raise ValueError('Segment path escapes output directory')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def identity_from_prompt(prompt):
    planners = [n for n in (prompt or {}).values() if n.get('class_type') in ('CineTimelinePlan','CineTimelineKeyframePlan')]
    if len(planners) != 1:
        return None
    inputs = planners[0].get('inputs', {})
    state = json.loads(inputs.get('timeline_state') or inputs.get('timeline_json') or '{}')
    meta = state.get('metadata', {})
    storage = meta.get('single_result_storage_id')
    shot = inputs.get('render_target_shot_id') or meta.get('render_target_shot_id')
    run = inputs.get('render_run_id') or meta.get('render_run_id')
    if not storage or not shot or not run:
        return None
    if sum(str(s.get('shot_id')) == str(shot) for s in state.get('shots', [])) != 1:
        raise ValueError('Single-result target shot is missing or ambiguous')
    return storage, str(shot)


def publish_video(target, save):
    """Keep the last successful video if save/normalization fails."""
    target = Path(target)
    temporary = target.with_name('.'+target.stem+'.'+uuid.uuid4().hex+'.partial'+target.suffix)
    try:
        save(str(temporary))
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise ValueError('New segment video is empty')
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def retire_previous_video(output, prompt, target):
    """Retire only the replaced current managed video, not an entire history folder."""
    planners = [n for n in (prompt or {}).values() if n.get('class_type') in ('CineTimelinePlan','CineTimelineKeyframePlan')]
    if len(planners) != 1:
        return False
    inputs = planners[0].get('inputs', {})
    state = json.loads(inputs.get('timeline_state') or inputs.get('timeline_json') or '{}')
    shot_id = inputs.get('render_target_shot_id') or state.get('metadata',{}).get('render_target_shot_id')
    shot = next((s for s in state.get('shots',[]) if s.get('shot_id') == shot_id), {})
    render = shot.get('metadata',{}).get('render',{})
    previous = next((v for v in render.get('versions',[]) if v.get('version_id') == render.get('active_version')), {})
    if previous.get('storage_type','output') != 'output':
        return False
    asset = str(previous.get('asset_id','')).replace('\\','/')
    # Accept our canonical files, previous counter-suffixed saves, and normalized imports.
    managed = (asset.startswith('CineTimeline/Segments/') or
               (asset.startswith('CineTimeline/') and re.search(r'_\d{5}_\.(mp4|mov|webm|mkv)$', asset)) or
               (asset.startswith('CineTimeline/imported_segments/') and '_normalized_' in asset))
    root = Path(output).resolve();old = (root / asset).resolve()
    if not managed or not old.is_relative_to(root) or old == Path(target).resolve() or old.suffix.lower() not in ('.mp4','.mov','.webm','.mkv'):
        return False
    def references(value):
        if isinstance(value,str):return value.replace('\\','/') == asset
        if isinstance(value,dict):return any(references(v) for v in value.values())
        if isinstance(value,list):return any(references(v) for v in value)
        return False
    if references([s for s in state.get('shots',[]) if s.get('shot_id') != shot_id]) or references(state.get('references',[])):
        return False
    try:
        old.unlink(missing_ok=True)
        return True
    except OSError as exc:
        logging.warning('CineTimeline: new video saved, replaced video cleanup failed: %s', exc)
        return False
