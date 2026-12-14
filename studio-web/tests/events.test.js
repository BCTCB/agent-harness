import {test} from 'node:test';
import assert from 'node:assert/strict';
import {RunEvents} from '../src/api/run-events.js';
import {StudioAPI} from '../src/api/studio-api.js';
class Source {
  constructor(url){this.url=url;this.handlers={};this.closed=false;Source.last=this;}
  addEventListener(kind,fn){this.handlers[kind]=fn;}
  emit(kind,data={}){this.handlers[kind](data);}
  close(){this.closed=true;}
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
test('SSE duplicates are ignored, a gap queries state, and disconnect only reads',async()=>{
  let reads=0;const statuses=[];
  const feed=new RunEvents('run',4,async()=>{reads++;},value=>statuses.push(value),Source);
  assert.equal(Source.last.url,'/api/v1/runs/run/events?after=4');
  Source.last.emit('update',{lastEventId:'4'});assert.equal(reads,0);
  Source.last.emit('update',{lastEventId:'7'});await tick();assert.equal(reads,1);
  Source.last.emit('error');await tick();assert.equal(reads,2);assert.equal(Source.last.closed,false);
  assert.match(statuses.at(-1),/重连/);
  Source.last.emit('end');assert.equal(Source.last.closed,true);assert.equal(reads,3);
  Source.last.emit('update',{lastEventId:'8'});assert.equal(reads,3);feed.close();
});
test('event bursts serialize full reads and navigation closes queued reads',async()=>{
  let finish,reads=0;const gate=new Promise(resolve=>finish=resolve);
  const feed=new RunEvents('run',0,async()=>{reads++;await gate;},()=>{},Source);
  Source.last.emit('update',{lastEventId:'1'});Source.last.emit('update',{lastEventId:'2'});Source.last.emit('update',{lastEventId:'3'});
  assert.equal(reads,1);feed.close();finish();await tick();assert.equal(reads,1);
});
test('invalid cursor and storage errors close streams visibly',async()=>{
  let status='',reads=0;
  new RunEvents('run',0,async()=>{reads++;},value=>status=value,Source);
  Source.last.emit('update',{lastEventId:'bad'});assert(Source.last.closed);assert.match(status,/错误/);assert.equal(reads,0);
  new RunEvents('run',0,async()=>{reads++;},value=>status=value,Source);
  Source.last.emit('stream-error');assert(Source.last.closed);assert.match(status,/不可用/);assert.equal(reads,1);
});
test('retry uses the supplied key and cancellation is an explicit separate action',async()=>{
  const requests=[];
  const api=new StudioAPI(async(url,options)=>{requests.push({url,...options});return new Response('{}',{headers:{'Content-Type':'application/json'}});});
  await api.retry('original','retained-key');await api.retry('original','retained-key');await api.cancel('original');
  assert.deepEqual(requests.slice(0,2).map(r=>[r.url,r.method,r.headers['Idempotency-Key']]),[['/api/v1/runs/original/retry','POST','retained-key'],['/api/v1/runs/original/retry','POST','retained-key']]);
  assert.equal(requests[2].url,'/api/v1/runs/original/cancel');assert.equal(requests[2].method,'POST');
});
