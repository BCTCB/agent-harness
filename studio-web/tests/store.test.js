import {test} from 'node:test';
import assert from 'node:assert/strict';
import {StudioAPI,APIError} from '../src/api/studio-api.js';
import {StudioStore} from '../src/state/store.js';
import {referenceKey} from '../src/features/model.js';
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const draft={config:{text:'initial'},edit_version:4};
const layout={editor_layout:{nodes:{},viewport:{x:0,y:0,zoom:1}},edit_version:8};
test('reference selection survives JSONB key order and optional null normalization',()=>{
  assert.equal(referenceKey({source:'node',node_id:'bank',path:['questions']}),referenceKey({path:['questions'],projection:null,node_id:'bank',source:'node'}));
  assert.notEqual(referenceKey({source:'input',path:['a']}),referenceKey({source:'input',path:['b']}));
  assert.notEqual(referenceKey({source:'node',node_id:'bank',path:['questions']}),referenceKey({source:'node',node_id:'bank',path:['questions'],projection:{kind:'array_field',path:['prompt']}}));
});
function fixture(overrides={}) {
  const api={application:async id=>({id}),draft:async()=>structuredClone(draft),layout:async()=>structuredClone(layout),revisions:async()=>[],runs:async()=>[],...overrides};
  return new StudioStore(api,()=>{},1e6);
}
test('in-flight autosave retains newer edits and uses the returned optimistic version',async()=>{
  const first=deferred(),calls=[];
  const store=fixture({saveDraft:async(id,config,version)=>{calls.push({config,version});return calls.length===1?first.promise:{config,edit_version:6};}});
  await store.open('app');store.edit(c=>c.text='first');const saving=store.flush();
  store.edit(c=>c.text='second');first.resolve({config:{text:'first'},edit_version:5});await saving;
  assert.deepEqual(calls,[{config:{text:'first'},version:4},{config:{text:'second'},version:5}]);
  assert.equal(store.state.active.config.text,'second');assert.equal(store.unsaved(),false);
});
test('draft failure remains visible and does not prevent independent layout save',async()=>{
  const conflict=new APIError(409,{error:{code:'edit_conflict',message:'conflict',field_path:'/edit_version'}});
  const store=fixture({saveDraft:async()=>{throw conflict;},saveLayout:async(id,editor_layout,version)=>{assert.equal(version,8);return {editor_layout,edit_version:9};}});
  await store.open('app');store.edit(c=>c.text='unsaved');store.edit(l=>l.viewport.x=40,'layout');
  await assert.rejects(store.flush(),error=>error===conflict);
  assert.equal(store.state.active.config.text,'unsaved');assert.equal(store.channels.config.error,conflict);
  assert.equal(store.channels.config.version,4);assert.equal(store.channels.layout.version,9);
  assert.equal(store.channels.layout.saved,store.channels.layout.seq);
  await assert.rejects(store.open('other'),error=>error===conflict);assert.equal(store.state.active.application.id,'app');
});
test('late application fetch cannot replace a more recent navigation',async()=>{
  const older=deferred();const store=fixture({application:id=>id==='old'?older.promise:Promise.resolve({id})});
  const opening=store.open('old');await store.open('new');older.resolve({id:'old'});await opening;
  assert.equal(store.state.active.application.id,'new');
});
test('API reports network and server errors without synthesizing an empty result',async()=>{
  const offline=new StudioAPI(async()=>{throw new TypeError('offline');});
  await assert.rejects(offline.applications(),error=>error instanceof APIError&&error.issue.code==='network_error');
  const failed=new StudioAPI(async()=>new Response(JSON.stringify({error:{code:'storage_unavailable',message:'unavailable',field_path:''}}),{status:503,headers:{'Content-Type':'application/json'}}));
  await assert.rejects(failed.runs('app'),error=>error.status===503&&error.issue.code==='storage_unavailable');
});
test('run submission preserves the caller idempotency key and frozen request',async()=>{
  let request;
  const api=new StudioAPI(async(path,options)=>{request={path,...options};return new Response('{"run_id":"one"}',{status:202,headers:{'content-type':'application/json'}});});
  const body={source:{kind:'draft',edit_version:7},mode:'simulate',inputs:{message:'hello'}};
  await api.submit(body,'same-key');assert.equal(request.headers['Idempotency-Key'],'same-key');assert.deepEqual(JSON.parse(request.body),body);
});
