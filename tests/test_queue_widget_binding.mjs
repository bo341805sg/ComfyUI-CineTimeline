import assert from 'node:assert/strict';
import { resolveTimelineQueueWidgets as resolve } from '../web_v90/lib/cine_queue_widgets.mjs';
const shot='ab817a64-5d8a-4f30-9455-df5d31bba2b7';
const job='a816d8b1-b690-406d-b237-416fac6f66bb';
function check(targetId,legacy=false){
 const source={name:'timeline_state',value:JSON.stringify({shots:[{shot_id:targetId}]})};
 const target={name:legacy?'old_target':'render_target_shot_id',value:targetId};
 const run={name:legacy?'old_run':'render_run_id',value:job};
 for(const order of [[source,target,run],[run,source,target]]){
  const bound=resolve(order);assert.equal(bound.source,source);assert.equal(bound.target,target);assert.equal(bound.run,run);assert.notEqual(bound.target,bound.run);
  bound.target.value=targetId;bound.run.value=job;assert.equal(target.value,targetId);
 }
}
check(shot);check(shot,true);check('SEGMENT_001');check('SEGMENT_001',true);
const source={name:'timeline_state',value:JSON.stringify({shots:[{shot_id:shot}]})};
const target={name:'render_target_shot_id',value:''};const run={name:'render_run_id',value:''};
assert.equal(resolve([source,target,run]).run,run);
assert.equal(resolve([source,{name:'render_run_id',value:shot},{name:'render_run_id',value:job}]).target.value,shot);
console.log('Passed UUID/legacy/empty/reordered queue widget binding cases');
