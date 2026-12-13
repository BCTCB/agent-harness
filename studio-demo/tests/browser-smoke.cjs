/* Real Chrome smoke test. Uses a fresh temporary profile and Node's built-in CDP client. */
const fs=require('node:fs/promises');
const path=require('node:path');
const os=require('node:os');
const {spawn}=require('node:child_process');
const assert=require('node:assert/strict');
const chrome=process.env.STUDIO_CHROME_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const base=process.env.STUDIO_DEMO_URL||'http://127.0.0.1:4173/';
const folder=path.resolve(__dirname,'..');
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const temporary=awaitableMain();
async function awaitableMain(){
  const profile=await fs.mkdtemp(path.join(os.tmpdir(),'agent-harness-browser-'));
  const processChrome=spawn(chrome,['--headless','--disable-gpu','--no-first-run','--no-default-browser-check','--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'],{stdio:'ignore'});
  let ws,sequence=0,port;
  const pending=new Map(),exceptions=[],requests=[];
  try{
    processChrome.on('error',error=>{console.error(error.message);});
    for(let i=0;i<100;i++){try{port=Number((await fs.readFile(path.join(profile,'DevToolsActivePort'),'utf8')).split('\n')[0]);if(port)break;}catch{}await sleep(100);}
    if(!port)throw new Error('Chrome did not expose its temporary debugging port.');
    const page=await(await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(base)}`,{method:'PUT'})).json();
    ws=new WebSocket(page.webSocketDebuggerUrl);
    await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
    ws.addEventListener('message',event=>{const message=JSON.parse(event.data);if(message.id){const entry=pending.get(message.id);if(entry){pending.delete(message.id);message.error?entry.reject(new Error(message.error.message)):entry.resolve(message.result);}}else if(message.method==='Runtime.exceptionThrown')exceptions.push(message.params.exceptionDetails);else if(message.method==='Network.requestWillBeSent')requests.push(message.params.request.url);});
    function send(method,params={}){return new Promise((resolve,reject)=>{const id=++sequence;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));setTimeout(()=>{if(pending.has(id)){pending.delete(id);reject(new Error(`CDP timeout: ${method}`));}},10000).unref();});}
    async function evaluate(expression){const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw new Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value;}
    async function until(expression){for(let i=0;i<150;i++){if(await evaluate(expression))return;await sleep(60);}throw new Error(`Browser wait failed: ${expression}`);}
    const click=selector=>evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
    const fill=(selector,value)=>evaluate(`(()=>{const el=document.querySelector(${JSON.stringify(selector)});el.value=${JSON.stringify(value)};el.dispatchEvent(new Event('input',{bubbles:true}));})()`);
    const state=()=>evaluate(`JSON.parse(localStorage.getItem('agent-harness-studio-demo:v1'))`);
    const current=async()=>{const s=await state();return s.apps.find(a=>a.id===s.activeAppId);};
    await send('Page.enable');await send('Runtime.enable');await send('Network.enable');
    await send('Emulation.setDeviceMetricsOverride',{width:1600,height:1050,deviceScaleFactor:1,mobile:false});
    await until(`document.querySelectorAll('[data-node]').length===8`);
    await evaluate(`localStorage.clear();location.reload()`);
    await until(`document.querySelectorAll('[data-node]').length===8`);await sleep(180);
    await fs.writeFile(path.join(folder,'preview.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false})).data,'base64'));
    const before=(await current()).draft.nodes.find(n=>n.id==='generate');
    const rect=await evaluate(`(()=>{const r=document.querySelector('[data-node="generate"] .node-top').getBoundingClientRect();return{x:r.x+r.width/2,y:r.y+20};})()`);
    await send('Input.dispatchMouseEvent',{type:'mousePressed',x:rect.x,y:rect.y,button:'left',clickCount:1});
    await send('Input.dispatchMouseEvent',{type:'mouseMoved',x:rect.x+34,y:rect.y+20,button:'left',buttons:1});
    await send('Input.dispatchMouseEvent',{type:'mouseReleased',x:rect.x+34,y:rect.y+20,button:'left',clickCount:1});
    await sleep(160);
    const after=(await current()).draft.nodes.find(n=>n.id==='generate');assert(after.x>before.x,'real pointer drag moves and persists node');
    await click('[data-action="undo"]');
    assert.equal((await current()).draft.nodes.find(n=>n.id==='generate').x,before.x);
    await click('.head-actions [data-action="test"]');
    await evaluate(`document.querySelector('#dialog-form [name="speed"]').value='150';document.querySelector('#dialog-form').requestSubmit();`);
    await until(`(()=>{const s=JSON.parse(localStorage.getItem('agent-harness-studio-demo:v1'));return s.apps[0].runs[0]?.status==='completed';})()`);
    let app=await current();assert.equal(app.runs[0].result.total,15);assert.equal(app.runs[0].revisions,1);assert.equal(app.runs[0].records.filter(r=>r.behavior==='review').length,2);
    assert.equal(app.runs[0].toolCallCount,3);assert.deepEqual(app.runs[0].toolCalls.map(c=>[c.toolId,c.output.total]),[['question_bank',undefined],['sum_minutes',18],['sum_minutes',15]]);
    await click('.head-actions [data-action="save-version"]');await fill('#dialog-form [name="notes"]','首次可交付版本');await evaluate(`document.querySelector('#dialog-form').requestSubmit()`);
    app=await current();assert.equal(app.versions.length,1);
    await click('.page-tab[data-view="use"]');await sleep(100);
    assert(await evaluate(`document.querySelector('#use-source').value!=='draft'`));
    await evaluate(`document.querySelector('#use-form').requestSubmit()`);
    await until(`(()=>{const s=JSON.parse(localStorage.getItem('agent-harness-studio-demo:v1'));return s.apps[0].runs[0]?.status==='completed'&&s.apps[0].runs[0]?.versionId!==null;})()`);
    await evaluate(`document.getElementById('toast-root').innerHTML=''`);
    await fs.writeFile(path.join(folder,'preview-result.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:true})).data,'base64'));
    await fill('#use-form [name="duration"]','10');
    await evaluate(`document.querySelector('#use-form [name="scenario"]').value='fail';document.querySelector('#use-form').requestSubmit();`);
    await until(`(()=>{const s=JSON.parse(localStorage.getItem('agent-harness-studio-demo:v1'));return s.apps[0].runs[0]?.status==='failed';})()`);
    app=await current();assert.equal(app.runs[0].result,null);assert(app.runs[0].versionId);
    const count=app.runs.length;
    await evaluate(`document.querySelector('#use-form [name="scenario"]').value='revise';document.querySelector('#use-form').requestSubmit();document.querySelector('#use-form').requestSubmit();`);
    assert.equal((await current()).runs.length,count+1,'duplicate submission must not create duplicate run');
    await click('[data-action="cancel"]');await sleep(450);assert.equal((await current()).runs[0].status,'cancelled');
    await send('Page.reload');await until(`document.querySelectorAll('[data-node]').length===8`);
    app=await current();assert.equal(app.versions.length,1);assert.equal(app.runs[0].status,'cancelled');
    await send('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});await sleep(200);
    const widths=await evaluate(`({scroll:document.documentElement.scrollWidth,viewport:innerWidth})`);assert(widths.scroll<=widths.viewport+1,'mobile body should not overflow horizontally');
    await fs.writeFile(path.join(folder,'preview-mobile.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false})).data,'base64'));
    await send('Emulation.setDeviceMetricsOverride',{width:1600,height:1050,deviceScaleFactor:1,mobile:false});
    await click('.page-tab[data-view="tools"]');await sleep(120);
    assert.equal(await evaluate(`document.querySelectorAll('.tool-card').length`),3);
    await evaluate(`document.getElementById('toast-root').innerHTML=''`);
    await fs.writeFile(path.join(folder,'preview-tools.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false})).data,'base64'));
    await click('[data-action="tool-definition"][data-tool-id="sum_minutes"]');
    assert(await evaluate(`document.querySelector('.modal').textContent.includes('结果 Schema')`));await click('[data-action="close-modal"]');
    await click('.rail [data-view="apps"]');await click('[data-action="new-app"]');
    await fill('#dialog-form [name="name"]','工具协作 · 学习方案助手');
    await evaluate(`document.querySelector('#dialog-form [name="template"][value="tools"]').checked=true;document.querySelector('#dialog-form').requestSubmit()`);
    assert.equal((await current()).draft.nodes.length,4);
    await click('[data-node="bank"]');
    await evaluate(`const limit=document.querySelector('[data-tool-arg="limit"][data-tool-arg-field="literal"]');limit.value='2';limit.dispatchEvent(new Event('change',{bubbles:true}));`);
    await click('[data-action="fit"]');await sleep(120);await evaluate(`document.getElementById('toast-root').innerHTML=''`);
    assert(await evaluate(`(()=>{const canvas=document.querySelector('#canvas-wrap').getBoundingClientRect();return [...document.querySelectorAll('[data-node]')].every(n=>{const r=n.getBoundingClientRect();return r.left>=canvas.left&&r.right<=canvas.right&&r.top>=canvas.top&&r.bottom<=canvas.bottom;});})()`),'fit shows the complete tool graph');
    await fs.writeFile(path.join(folder,'preview-tool-workflow.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:false})).data,'base64'));
    const waitActive=status=>until(`(()=>{const s=JSON.parse(localStorage.getItem('agent-harness-studio-demo:v1'));return s.apps.find(a=>a.id===s.activeAppId).runs[0]?.status===${JSON.stringify(status)};})()`);
    await click('.head-actions [data-action="test"]');
    await evaluate(`document.querySelector('#dialog-form [name="speed"]').value='150';document.querySelector('#dialog-form [name="scenario"][value="pass"]').checked=true;document.querySelector('#dialog-form').requestSubmit()`);
    await waitActive('completed');app=await current();
    assert.equal(app.runs[0].toolCallCount,2);assert.equal(app.runs[0].toolCalls[0].owner,'node');assert.equal(app.runs[0].toolCalls[0].output.questions.length,2);assert.equal(app.runs[0].toolCalls[1].owner,'agent');assert.equal(app.runs[0].result.total,15);assert.match(app.runs[0].result.sections[1].content,/2 道/);
    await click('[data-node="bank"]');await click('[data-inspector-tab="calls"]');assert(await evaluate(`document.querySelector('#inspector').textContent.includes('question_bank')`));
    await click('.page-tab[data-view="use"]');
    await click('[data-action="run-detail"]');await evaluate(`document.getElementById('toast-root').innerHTML='';document.querySelector('.modal .tool-call').open=true`);
    await fs.writeFile(path.join(folder,'preview-tool-result.png'),Buffer.from((await send('Page.captureScreenshot',{format:'png',captureBeyondViewport:true})).data,'base64'));
    await click('.modal [data-action="close-modal"]');
    for(const scenario of ['tool_failure','tool_timeout']){
      await evaluate(`document.querySelector('#use-form [name="scenario"]').value=${JSON.stringify(scenario)};document.querySelector('#use-form').requestSubmit()`);
      await waitActive('failed');app=await current();assert.equal(app.runs[0].result,null);assert.equal(app.runs[0].toolCallCount,1);assert.equal(app.runs[0].toolCalls[0].error.code,scenario==='tool_timeout'?'timeout':'execution_failed');
    }
    await click('.page-tab[data-view="tools"]');await click('[data-action="roles"]');await click('[data-action="select-role"][data-role-id="planner"]');
    await evaluate(`document.querySelectorAll('[name="allowedTools"]').forEach(el=>el.checked=false);document.querySelector('#dialog-form').requestSubmit()`);
    assert.deepEqual((await current()).draft.roles.find(r=>r.id==='planner').allowedTools,[]);
    await click('.page-tab[data-view="use"]');await evaluate(`document.querySelector('#use-form [name="scenario"]').value='pass';document.querySelector('#use-form').requestSubmit()`);
    await waitActive('completed');app=await current();assert.equal(app.runs[0].toolCallCount,1);assert.equal(app.runs[0].toolCalls[0].owner,'node');
    await click('.page-tab[data-view="tools"]');await click('[data-tool-enabled="question_bank"]');
    const priorRuns=(await current()).runs.length;await click('.head-actions [data-action="test"]');
    assert(await evaluate(`document.querySelector('.modal').textContent.includes('请选择已启用的工具')`));assert.equal((await current()).runs.length,priorRuns);
    assert.deepEqual(exceptions,[],'browser should have no uncaught script errors');
    assert(requests.every(url=>url.startsWith(base)||url.startsWith('data:')),'application must not request any remote service');
    console.log(JSON.stringify({passed:true,checks:['real pointer dragging and undo','revision and exact-candidate approval','version save and version-bound use','failed revision with no final result','duplicate submit guard','cancellation','reload persistence','390px layout','Agent tool calls shared across revisions','tool catalogue and schema display','explicit tool-node parameter editing and data use','two tool origins and actual records','tool failure and timeout without delivery','role permission revocation affects execution','disabled tool preflight prevents run','no uncaught browser errors','no external application requests'],screenshots:['preview.png','preview-result.png','preview-mobile.png','preview-tools.png','preview-tool-workflow.png','preview-tool-result.png']},null,2));
  }finally{ws?.close();processChrome.kill('SIGTERM');await sleep(350);await fs.rm(profile,{recursive:true,force:true}).catch(()=>{});}
}
Promise.resolve(temporary).catch(error=>{console.error(error);process.exitCode=1;});
