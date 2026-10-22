// UUID shot ids are valid. Never infer a run widget from UUID shape alone
// before excluding the target widget and respecting canonical widget names.
export function resolveTimelineQueueWidgets(widgets, source = null) {
  widgets ||= [];
  const timeline = (widget) => {
    try { const value = JSON.parse(String(widget?.value || "")); return Array.isArray(value?.shots) ? value : null; }
    catch { return null; }
  };
  source = source && widgets.includes(source) && timeline(source) ? source
    : widgets.find(w => w.name === "timeline_state" && timeline(w)) || widgets.find(w => timeline(w)) || null;
  const others = widgets.filter(w => w !== source && w.name !== "cine_legacy_hidden");
  const ids = new Set((timeline(source)?.shots || []).map(s => String(s.shot_id || "")));
  const target = others.find(w => w.name === "render_target_shot_id")
    || others.find(w => ids.has(String(w.value || "").trim()))
    || others.find(w => /^SEGMENT_\d+$/i.test(String(w.value || "").trim())) || null;
  const remaining = others.filter(w => w !== target);
  const run = remaining.find(w => w.name === "render_run_id")
    || remaining.find(w => /^[0-9a-f-]{24,}$/i.test(String(w.value || "").trim()) && !ids.has(String(w.value || "").trim())) || null;
  return { source, target, run };
}
