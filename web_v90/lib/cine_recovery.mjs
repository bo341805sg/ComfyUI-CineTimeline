// Independent postprocessing recovery; never enqueue the H3 authoring/sampling graph.
const link = value => Array.isArray(value) && value.length === 2 && Number.isInteger(value[1]);
const node = (class_type, inputs) => ({class_type, inputs});

export function buildH3Retry(output, checkpoint) {
  if (!checkpoint.refinement_cache?.ready) throw new Error("当前结果没有完整修复缓存，无法执行修复");
  const combined = Object.entries(output).filter(([, n]) => ["MiniMaxH3LatentUpscaleCombined", "CinePrepareSameSize"].includes(n.class_type));
  const dependsOn = (id, wanted, seen = new Set()) => {
    if (String(id) === String(wanted)) return true;
    if (seen.has(String(id))) return false;
    seen.add(String(id));
    return Object.values(output[id]?.inputs || {}).some(v => link(v) && dependsOn(v[0], wanted, seen));
  };
  const decoders = Object.entries(output).filter(([id, n]) => n.class_type === "CineH3AVDecode"
    && combined.length === 1 && dependsOn(id, combined[0][0]));
  if (combined.length !== 1 || decoders.length !== 1) throw new Error("无法唯一识别 H3 精修分支");
  const [combinedId, original] = combined[0];
  const adjusted = structuredClone(output);
  adjusted[combinedId] = node("CinePrepareSameSize", {samples: ["cine_refinement_cache", 0],
    positive: ["cine_refinement_cache", 1], negative: ["cine_refinement_cache", 2]});
  const refinementSamplers = Object.entries(adjusted).filter(([, n]) => n.class_type === "SamplerCustomAdvanced" && n.inputs.latent_image?.[0] === combinedId);
  if (refinementSamplers.length !== 1) throw new Error("无法唯一识别原尺寸修复采样器");
  const [samplerId, refinementSampler] = refinementSamplers[0];
  const oldNoise = original.inputs.noise;
  const sourceNoise = link(oldNoise) ? output[oldNoise[0]] : output[refinementSampler.inputs.noise?.[0]];
  adjusted.cine_repair_noise = node("RandomNoise", {noise_seed: sourceNoise?.inputs?.noise_seed ?? 2026090501});
  refinementSampler.inputs.noise = ["cine_repair_noise", 0];
  const frames = [decoders[0][0], 0], audio = [decoders[0][0], 1];
  if (!link(frames) || !link(audio)) throw new Error("H3 精修输出未连接");
  const allowed = new Set(["CinePrepareSameSize", "MiniMaxH3Pass2StaggeredScheduler", "CineH3ConditioningGrid",
    "SamplerCustomAdvanced", "KSamplerSelect", "BasicScheduler", "BasicGuider", "DisableNoise", "RandomNoise", "CineH3AVDecode",
    "H3LatentPhaseBarrier", "UNETLoader", "SelectModelDevice", "CineH3TurboLoRA", "VAELoader", "SelectVAEDevice",
    "PrimitiveInt", "PrimitiveFloat", "ModelAttentionBackend", "PatchSageAttentionKJ", "BlockSparseAttention", "Power Lora Loader (rgthree)"]);
  const prompt = {cine_refinement_cache: node("CineLoadRefinementCheckpoint", {checkpoint_id: checkpoint.checkpoint_id})};
  const pending = [String(frames[0]), String(audio[0])];
  while (pending.length) {
    const id = pending.pop(); if (prompt[id]) continue;
    const n = adjusted[id];
    if (!n || !allowed.has(n.class_type)) throw new Error("精修依赖超出独立后处理范围，已停止：" + (n?.class_type || id));
    // Both planner classes return their input MODEL unchanged in slot 0.
    // Bypass that identity edge only; never execute planning/AIPM for refinement.
    const seenPlanners = new Set();
    while (link(n.inputs?.model) && ["CineTimelinePlan", "CineTimelineKeyframePlan"].includes(adjusted[n.inputs.model[0]]?.class_type)) {
      const [plannerId, slot] = n.inputs.model;
      if (slot !== 0 || seenPlanners.has(String(plannerId))) throw new Error("精修模型规划器连接无效，未提交");
      seenPlanners.add(String(plannerId));
      const upstream = adjusted[plannerId].inputs?.model;
      if (!link(upstream)) throw new Error("时间轴上游模型未连接，未提交精修");
      n.inputs.model = [...upstream];
    }
    prompt[id] = n;
    for (const v of Object.values(n.inputs || {})) if (link(v)) pending.push(String(v[0]));
  }
  const samplers = Object.values(prompt).filter(n => n.class_type === "SamplerCustomAdvanced");
  if (samplers.length !== 1 || samplers[0].inputs.latent_image?.[0] !== combinedId)
    throw new Error("检测到额外采样器或生成依赖，未提交精修");
  const guider = prompt[samplers[0].inputs.guider?.[0]];
  if (guider?.class_type !== "BasicGuider" || !link(guider.inputs.model) || output.cine_refinement_device)
    throw new Error("无法为精修模型建立独立设备上下文");
  prompt.cine_refinement_device = node("CineRefinementDeviceGuard", {model: guider.inputs.model});
  guider.inputs.model = ["cine_refinement_device", 0];
  for (const id of ["cine_recovery_save"])
    if (output[id] || prompt[id]) throw new Error("精修节点编号冲突");
  const decoder = prompt[decoders[0][0]].inputs;
  prompt.cine_recovery_save = node("CineSaveRepairVersion", {samples: [samplerId, 1], images: frames, audio,
    video_vae: decoder.video_vae, audio_vae: decoder.audio_vae, checkpoint_id: checkpoint.checkpoint_id});
  return prompt;
}

export function buildFlashRetry(output, checkpoint) {
  const restores = Object.entries(output).filter(([,n]) => n.class_type === "TEFlashVSRRestore");
  if (restores.length !== 1) throw new Error("需要唯一一条 FlashVSR 分支，未提交任务");
  const [restoreId, restore] = restores[0];
  const prompt = {}, pending = [];
  const inputs = structuredClone(restore.inputs);
  inputs.frames = ["cine_recovery_video", 0];
  inputs.scale = 2;
  prompt[restoreId] = node(restore.class_type, inputs);
  for (const [name, value] of Object.entries(inputs)) if (name !== "frames" && link(value)) pending.push(String(value[0]));
  const allowed = new Set(["TEFlashVSRModelLoader", "TEFlashVSRTuning", "PrimitiveInt", "PrimitiveFloat", "PrimitiveBoolean"]);
  while (pending.length) {
    const id = pending.pop();
    if (prompt[id]) continue;
    const item = output[id];
    if (!item || !allowed.has(item.class_type)) throw new Error("FlashVSR 依赖超出白名单，避免触发主模型已停止");
    prompt[id] = structuredClone(item);
    for (const value of Object.values(item.inputs || {})) if (link(value)) pending.push(String(value[0]));
  }
  for (const id of ["cine_recovery_video", "cine_recovery_create", "cine_recovery_save"]) {
    if (output[id] || prompt[id]) throw new Error("恢复任务节点编号冲突");
  }
  prompt.cine_recovery_video = node("VHS_LoadVideoPath", {
    video: checkpoint.video_path, force_rate: 0, custom_width: 0, custom_height: 0,
    frame_load_cap: 0, skip_first_frames: 0, select_every_nth: 1, format: "None"});
  prompt.cine_recovery_create = node("CreateVideo", {images: [restoreId, 0],
    audio: ["cine_recovery_video", 2], fps: checkpoint.fps, bit_depth: 8, color_space: "sRGB"});
  prompt.cine_recovery_save = node("CineSaveNormalizedVideo", {video: ["cine_recovery_create", 0],
    filename_prefix: "CineTimeline/Recovered/flash", format: "mp4", codec: "h264",
    "codec.encoding": "re-encode", "codec.encoding.crf": 18, latent_path: ""});
  return prompt;
}

async function verified(controller, shotId, api, checkpointId = null, saved = null, mode = null, expected = null, resultId = null) {
  controller.commitPendingPromptEditors();
  const snapshot = JSON.stringify(controller.state);
  const response = await api.fetchApi("/cinetimeline/native-checkpoint", {method: "POST",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify({
      timeline: JSON.parse(snapshot), shot_id: shotId, planner_id: String(controller.node.id),
      checkpoint_id: checkpointId, result: saved, stage_mode: mode,
      expected_source: expected?.checkpoint_id, expected_active: expected?.source_active_version,
      result_checkpoint_id: resultId})});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "原片校验失败");
  if (JSON.stringify(controller.state) !== snapshot) throw new Error("校验期间时间轴发生变化，请重新操作");
  return result.checkpoint;
}

function register(controller, record, saved, versionKey, flash) {
  const b = record.binding;
  const manifest = {schema: "cine_segment_manifest", shot_id: b.shot_id, render_run_id: b.render_run_id,
    latent_path: record.boundary_latent_path, latent_sha256: record.boundary_latent_sha256,
    boundary_latent_path: record.boundary_latent_path, boundary_latent_sha256: record.boundary_latent_sha256,
    width: record.width * (flash && flash !== "h3" ? 2 : 1), height: record.height * (flash && flash !== "h3" ? 2 : 1),
    boundary_width: record.width, boundary_height: record.height};
  // Reconstruct predecessor identity from the same already-validated timeline.
  const index = controller.state.shots.findIndex(s => s.shot_id === b.shot_id);
  const shot = controller.state.shots[index];
  manifest.transition = shot.transition || "cut";
  if (manifest.transition === "motion_context" && index > 0) {
    const previous = controller.state.shots[index - 1];
    const render = controller.ensureShotRenderMetadata(previous);
    const version = render.versions.find(v => v.version_id === render.active_version);
    manifest.source_shot_id = previous.shot_id;
    manifest.source_version_id = version?.version_id || "";
    manifest.source_latent_sha256 = version?.latent_sha256 || "";
  }
  if (flash && !controller.ensureShotRenderMetadata(shot).active_version)
    register(controller, record, record.saved, "native_" + record.checkpoint_id, false);
  const previousActive = controller.ensureShotRenderMetadata(shot).active_version;
  controller.registerSegmentVideo(saved, versionKey, {targetId: b.shot_id, runId: b.render_run_id, postprocess: Boolean(flash)}, manifest);
  const render = controller.ensureShotRenderMetadata(shot);
  const version = render.versions.find(v => v.version_id === render.active_version);
  if (!version || version.render_run_id !== b.render_run_id) throw new Error("结果未能绑定目标分段，文件已保留");
  version.checkpoint_id = record.checkpoint_id;
  version.postprocess_status = flash === "h3" ? "h3_completed" : flash ? "flash_completed" : "native_only";
  version.note = flash === "h3" ? "H3 原尺寸修复" : flash ? "FlashVSR 2×（当前采用片源）" : "当前片段结果";
  const native = record.native_saved || record.saved;
  shot.metadata.native_preview = {...native, asset_id: native.subfolder + "/" + native.filename, storage_type: "output"};
  if (flash) {
    shot.metadata.postprocess_preview = version.version_id;
    shot.metadata[flash === "h3" ? "repair_preview" : "upscale_preview"] = version.version_id;
    if (previousActive) render.active_version = previousActive;
  }
  controller.transientMessage = flash ? "结果已保存；当前采用版本未改变。满意后点击采用修复版，再继续修复或放大。" : "已采用保存的当前片段结果，续接缓存可用。";
  controller.sync();
}

export async function recoverNative(controller, shotId, flash, {app, api}) {
  if (controller.recoveryBusy || controller.autoAssemblyActive) {
    controller.transientMessage = "已有后处理或自动串联正在进行，请等待结束。";
    controller.render();
    return;
  }
  controller.recoveryBusy = true;
  let job, current;
  try {
    controller.transientMessage = "正在校验原片及续接缓存…";
    controller.render();
    if (controller.state.metadata?.render_run_id) {
      const response = await api.fetchApi('/queue');
      if (!response.ok) throw new Error('无法确认生成队列状态，未提交后处理');
      const queue = await response.json();
      if (queue.queue_running?.length || queue.queue_pending?.length)
        throw new Error('生成队列尚未完成，请等待后再执行后处理');
      // A missed completion event may leave a browser-only lock. Release only
      // after checking an empty server queue; checkpoint binding is still verified.
      delete controller.state.metadata.render_run_id;
      delete controller.state.metadata.render_target_shot_id;
      if (controller.runWidget) controller.runWidget.value = '';
      if (controller.targetWidget) controller.targetWidget.value = '';
      controller.persistStateOnly?.();
    }
    const mode = flash === "h3" ? "h3" : flash ? "flash" : "native";
    let record = await verified(controller, shotId, api, null, null, mode);
    current = controller.state.shots.find(s => s.shot_id === shotId);
    if (!flash) {
      record = await verified(controller, shotId, api, record.root_checkpoint_id, null, "restore");
      register(controller, record, record.saved, "native_" + record.checkpoint_id, false);
      return;
    }
    job = current.metadata.checkpoint_retry;
    if (job?.status === "pending" && (job.checkpoint_id !== record.checkpoint_id ||
        (job.source_active_version !== undefined && job.source_active_version !== record.source_active_version)))
      throw new Error("已有其他片源的后处理任务，请先完成该任务；不会重复排队");
    if (!(job?.checkpoint_id === record.checkpoint_id && job.status === "pending")) {
      const graph = await app.graphToPrompt(controller.node.graph || app.graph);
      const prompt = flash === "h3" ? buildH3Retry(graph.output || {}, record) : buildFlashRetry(graph.output || {}, record);
      // graphToPrompt may yield while the user edits the timeline.
      await verified(controller, shotId, api, record.root_checkpoint_id, null, mode, record);
      const queued = await api.queuePrompt(0, {output: prompt, workflow: {}});
      if (!queued?.prompt_id) throw new Error("后处理任务未返回编号");
      job = {checkpoint_id: record.checkpoint_id, source_active_version: record.source_active_version,
        prompt_id: queued.prompt_id, status: "pending", mode: flash === "h3" ? "h3" : "flash"};
      current.metadata.checkpoint_retry = job;
      controller.sync();
    }
    if ((job.mode || "flash") !== (flash === "h3" ? "h3" : "flash")) throw new Error("已有另一种后处理任务，请先完成或查询该任务");
    controller.transientMessage = flash === "h3" ? "正在修复当前采用版本，保持原尺寸；不重新生成片段。" : "正在放大当前采用版本；无需先修复片段。";
    controller.render();
    for (let i = 0; i < 1800; i++) {
      const response = await api.fetchApi(`/history/${encodeURIComponent(job.prompt_id)}`);
      if (!response.ok) throw new Error("任务状态读取失败；原片保留，可再次点击继续查询");
      const history = (await response.json())[job.prompt_id];
      if (history?.status?.status_str === "error") {
        job.status = "failed";
        throw new Error("后处理失败；原片保留，可重试或采用原片");
      }
      if (history?.status?.completed) {
        job.status = "completed";
        const out = history.outputs?.cine_recovery_save;
        const saved = [...(out?.images || []), ...(out?.videos || [])].find(s => /\.mp4$/i.test(s.filename || ""));
        if (!saved) throw new Error("任务已结束但没有视频记录，请查看历史");
        const latest = await verified(controller, shotId, api, record.root_checkpoint_id, saved, mode, record, out?.cine_checkpoint_id?.[0]);
        register(controller, latest, saved, job.prompt_id, flash);
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    throw new Error("等待超时；任务记录和原片保留，再次点击可继续查询");
  } catch (error) {
    controller.transientMessage = "恢复未完成：" + String(error?.message || error);
  } finally {
    controller.recoveryBusy = false;
    controller.sync();
  }
}
