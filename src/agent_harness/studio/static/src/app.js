import {StudioAPI, APIError} from './api/studio-api.js';
import {RunEvents} from './api/run-events.js';
import {StudioStore, clone} from './state/store.js';
import {labels, nodeIcons, references, referenceKey, inputSchema, addNode, parseForm, uid} from './features/model.js';
import {icon} from './icons.js';

const $ = selector => document.querySelector(selector);
const e = value => String(value).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const json = value => e(JSON.stringify(value, null, 2));
const api = new StudioAPI();
const query = new URLSearchParams(location.search);
const ui = {view: query.get('view') || 'apps', node: null, edge: null, tab: 'config', inspect: innerWidth > 1000,
  palette: false, connect: null, connecting: false, busy: true, issues: [], modal: null,
  source: query.get('source') || 'draft', sourcePhase: 'empty', sourceConfig: null, sourceError: null,
  fixture: 'schema_v1', runPhase: 'empty', run: null, requestedRun: null, runError: null, feed: null, streamStatus: '', runGeneration: 0, readSequence: 0, mode: 'simulate', retrySubmission: null,
  sourceGeneration: 0, submission: null, inputValues: {}, listPhase: 'ready', listError: null, search: '', filter: 'all'};
const store = new StudioStore(api, event => event === 'save' ? renderSave() : render());
const s = store.state;
const active = () => s.active;
const config = () => active().config;
const nodes = () => config().workflow.nodes;
const node = () => nodes().find(item => item.id === ui.node);
const edge = () => config().workflow.edges.find(item => item.id === ui.edge);
const statusNames = {accepted: '已受理', running: '运行中', completed: '已完成', failed: '失败', cancelled: '已取消', interrupted: '已中断', reserved: '已预留', rejected: '已拒绝'};
const badge = status => `<span class="badge ${status === 'completed' ? 'green' : ['failed', 'interrupted', 'rejected'].includes(status) ? 'red' : 'blue'}">${e(statusNames[status])}</span>`;
const when = value => new Date(value).toLocaleString('zh-CN', {hour12: false});
let fieldSequence = 0, toastTimer, drag;
function btn(action, text, ico, css = '', attrs = '') {
  return `<button type="button" class="btn ${css}" data-action="${action}" ${attrs}>${ico ? icon(ico) : ''}${e(text)}</button>`;
}
function field(label, control, help = '') {
  const id = 'field-' + ++fieldSequence;
  control = control.replace(/<(input|select|textarea)\b/, `<$1 id="${id}"`);
  return `<div class="field"><label for="${id}">${e(label)}</label>${control}${help ? `<span class="help">${e(help)}</span>` : ''}</div>`;
}
function input(name, value, attrs = '') { return `<input class="control" name="${e(name)}" value="${e(value)}" ${attrs}>`; }
function textarea(name, value, attrs = '') { return `<textarea class="control" name="${e(name)}" ${attrs}>${e(value)}</textarea>`; }
function select(name, options, value, attrs = '') {
  if(value!==undefined&&value!==null&&value!==''&&!options.some(item=>String(typeof item==='string'?item:item.value)===String(value)))options=[{value,label:'当前值（不可用） · '+value},...options];
  return `<select class="control" name="${e(name)}" ${attrs}>${options.map(item => {
    const v = typeof item === 'string' ? item : item.value, text = typeof item === 'string' ? item : item.label;
    return `<option value="${e(v)}" ${String(v) === String(value) ? 'selected' : ''}>${e(text)}</option>`;
  }).join('')}</select>`;
}
function refSelect(name, ref, attrs = '') {
  const options = references(config(), s.catalog);
  const matching=ref?options.find(option=>referenceKey(JSON.parse(option.value))===referenceKey(ref)):null;
  const value=matching?matching.value:JSON.stringify(ref);
  if (ref && !matching) options.unshift({value, label: '当前引用 · ' + value});
  return select(name, [{value: '', label: '选择数据来源'}, ...options], value, attrs);
}
function notice(text, type = '') { return `<div class="notice ${type}">${e(text)}</div>`; }
function toast(text, error = false) {
  clearTimeout(toastTimer); $('#toast-root').innerHTML = `<div class="toast" role="status">${icon(error ? 'alert' : 'check')}<span>${e(text)}</span></div>`;
  toastTimer = setTimeout(() => $('#toast-root').innerHTML = '', 4500);
}
function showError(error) {
  console.error(error);
  if(ui.runPhase==='submitting')ui.runPhase='empty';
  ui.issues = error instanceof APIError ? error.issues : [{code: 'ui_error', message: error.message, field_path: ''}];
  if (ui.modal) { ui.modal.error=ui.issues; const target = $('#dialog-error'); if (target) target.innerHTML = issueList(ui.issues); }
  else { render(); toast(error.message, true); }
}
function issueList(issues) {
  return `<div class="notice error" role="alert">${issues.map(issue => `<div class="issue-row"><button type="button" data-action="locate" data-issue="${e(JSON.stringify(issue))}">${e(issue.code)} · ${e(issue.message)}<small class="mono">${e(issue.field_path)}</small></button></div>`).join('')}</div>`;
}
function mutate(fn, kind = 'config', redraw = true) {
  if (ui.busy) return;
  store.edit(fn, kind); ui.issues = []; if (redraw) render();
}
function syncURL() {
  const params = new URLSearchParams({view: ui.view});
  if (active()) params.set('app', active().application.id);
  if (ui.view === 'use') params.set('source', ui.source);
  if (ui.requestedRun) params.set('run', ui.requestedRun);
  history.replaceState(null, '', '?' + params);
}
function closeFeed() { if(ui.feed)ui.feed.close(); ui.feed=null; }
function cancelRead() { closeFeed(); ui.runGeneration++; ui.sourceGeneration++; }
function clearRun() { closeFeed(); ui.runGeneration++; ui.run = null; ui.requestedRun = null; ui.runPhase = 'empty'; ui.runError = null; ui.retrySubmission = null; ui.streamStatus = ''; }
async function navigate(view) {
  if (active()&&['apps','use'].includes(view)) await store.flush();
  cancelRead(); ui.view = view; ui.modal = null; ui.issues = [];
  if (view === 'apps') {
    s.phase = 'loading'; render();
    try { s.applications = await api.applications(); s.phase = 'ready'; s.error = null; }
    catch (error) { s.phase = 'error'; s.error = error; }
  } else if (!active()) { ui.view = 'apps'; }
  else if (view === 'runs' || view === 'versions') await loadLists();
  syncURL(); render();
  if (ui.view === 'use') await loadSource(ui.source);
  else if (ui.view === 'runs' && ui.run) await loadRun(ui.run.record.run_id);
}
async function loadLists() {
  ui.listPhase='loading';ui.listError=null;render();
  try{await store.refreshLists();ui.listPhase='ready';}
  catch(error){ui.listPhase='error';ui.listError=error;}
  render();
}
async function openApp(id) {
  cancelRead(); clearRun(); ui.source = 'draft'; ui.mode = 'simulate'; ui.sourceConfig = null; ui.sourcePhase = 'empty'; ui.sourceError = null; ui.submission = null;
  await store.open(id);
  if (s.phase !== 'ready') return;
  ui.view = 'editor'; ui.node = config().workflow.entry_node; ui.edge = null; ui.issues = []; ui.modal = null; ui.inspect = innerWidth>1000;
  ui.fixture = config().workflow.revision_regions.length?'learning_revise_v1':nodes().some(item => item.type === 'tool' && item.tool_id === 'question_bank') ? 'tools_learning_v1' : 'schema_v1';
  syncURL(); render();
}
function nav(view, text, ico) { return `<button class="rail-btn ${ui.view === view ? 'active' : ''}" data-view="${view}" aria-label="${text}">${icon(ico)}<span>${text}</span></button>`; }
function shell(content) {
  return `<div class="shell"><aside class="rail"><div class="brandmark">${icon('layers')}</div><nav class="rail-nav" aria-label="主导航">${nav('apps', '应用', 'grid')}${nav('editor', '编排', 'workflow')}${nav('use', '使用', 'play')}${nav('tools', '工具', 'wrench')}${nav('runs', '记录', 'history')}${nav('versions', '版本', 'versions')}</nav><div class="rail-bottom">${btn('help', '指南', 'info', 'rail-btn')}</div></aside><main class="main-shell"><header class="topbar"><div class="row"><div class="wordmark">Agent Harness <span>Studio</span></div><span class="divider"></span><span class="crumb">我的工作空间</span></div><div class="top-actions"><span class="local-note">${icon('shield')}本地服务 · PostgreSQL</span><span class="badge blue">${s.capabilities?.live_enabled?'真实接入已授权':'真实接入已停止'}</span>${btn('budgets','累计额度','shield','ghost sm')}${btn('import', '导入应用', 'upload', 'ghost sm')}</div></header>${content}</main></div>`;
}
function header() {
  const a = active().application;
  return `<section class="page-head"><div class="page-heading"><div class="grow"><div class="row small muted">应用 / <span class="badge">${a.current_revision_id ? '已有保存版本' : '未保存版本'}</span></div><button class="app-title" data-action="rename"><h1>${e(a.name)}</h1>${icon('edit')}</button><p>${e(a.description)}</p></div><div class="head-actions">${btn('settings', '运行设置', 'settings')}${btn('validate', '校验流程', 'shield')}${btn('save-version', '保存版本', 'save')}${btn('test', '测试运行', 'play', 'primary')}</div></div><nav class="page-tabs" aria-label="应用视图">${[['editor','流程编排','workflow'],['use','使用应用','play'],['runs','运行记录','history'],['versions','版本管理','versions'],['tools','工具目录','wrench']].map(([view,text,ico]) => `<button class="page-tab ${ui.view === view ? 'active' : ''}" data-view="${view}">${icon(ico)}${text}</button>`).join('')}</nav></section>`;
}
function appsView() {
  const apps = s.applications.filter(item => (item.name + item.description).toLowerCase().includes(ui.search.toLowerCase()));
  return `<section class="content-page"><div class="section-top"><div><h1>我的应用</h1><p class="page-description">把角色、数据与工具编排成可追溯的工作流。</p></div>${btn('new', '新建应用', 'plus', 'primary')}</div><div class="searchbox">${icon('search')}${input('search', ui.search, 'placeholder="搜索应用" aria-label="搜索应用"')}</div><div class="apps-grid">${apps.map(a => `<article class="app-card" data-app="${a.id}"><div class="app-card-icon">${icon('workflow')}</div><h3>${e(a.name)}</h3><p>${e(a.description)}</p><div class="card-meta"><span>${a.node_count} 个节点</span><span>${a.run_count} 次运行</span><span>${a.current_version === null ? '草稿' : 'v' + a.current_version}</span></div><div class="row wrap">${btn('open', '打开应用', 'external', 'soft', `data-id="${a.id}"`)}${btn('copy-app', '复制', 'copy', 'ghost sm', `data-id="${a.id}"`)}${btn('delete-app', '删除', 'trash', 'ghost danger sm', `data-id="${a.id}"`)}</div></article>`).join('')}<button class="create-card" data-action="new">${icon('plus')}<span>从空白或模板创建</span><small>配置由服务端保存</small></button></div>${apps.length === 0 ? notice(ui.search ? '没有匹配的应用。' : '还没有应用，选择模板开始。') : ''}</section>`;
}
function position(id) {
  return active().layout.nodes[id] || {x: 60 + nodes().findIndex(n => n.id === id) * 230, y: 140};
}
function edgesView() {
  return `<defs><marker id="arrow" markerWidth="9" markerHeight="9" refX="8" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8" fill="#aab7cf"/></marker></defs>` + config().workflow.edges.map(item => {
    if (!nodes().some(n => n.id === item.source) || !nodes().some(n => n.id === item.target)) return '';
    const a = position(item.source), b = position(item.target), x = a.x + 194, y = a.y + 53, endX = b.x, endY = b.y + 53;
    const distance = Math.max(60, Math.abs(endX - x) * .5);
    const backward=endX<=x+20, lane=y===endY?y+90+config().workflow.edges.indexOf(item)*5:(y+endY)/2;
    const d=backward?`M${x},${y} C${x+45},${y} ${x+45},${lane} ${x},${lane} L${endX-35},${lane} L${endX-35},${endY} L${endX},${endY}`:`M${x},${y} C${x + distance},${y} ${endX - distance},${endY} ${endX},${endY}`;
    return `<path class="edge-hit" data-edge="${e(item.id)}" d="${d}"/><path class="edge ${item.branch === 'feedback' ? 'feedback' : ''} ${ui.edge === item.id ? 'selected' : ''}" data-edge="${e(item.id)}" d="${d}" marker-end="url(#arrow)"/><text class="edge-label" x="${(x + endX)/2}" y="${(backward?lane:(y + endY)/2) - 8}">${e(item.branch)}</text>`;
  }).join('');
}
function editorView() {
  const vp = active().layout.viewport;
  return `<section class="workspace"><div class="workflow-topline"><div class="row wrap">${btn('palette', '组件与角色', 'plus', 'sm')}${btn('undo', '撤销', 'undo', 'ghost sm', store.history.undo.length ? '' : 'disabled')}${btn('redo', '重做', 'redo', 'ghost sm', store.history.redo.length ? '' : 'disabled')}${btn('connect', ui.connecting ? '退出连线' : '连接节点', 'link', ui.connecting ? 'soft sm' : 'ghost sm')}${btn('add-edge', '添加连线', 'plus', 'ghost sm')}</div><span class="hint">连线控制顺序 · 映射传递数据</span></div><div class="editor ${ui.inspect ? '' : 'without-inspector'}"><aside class="library ${ui.palette ? 'open' : ''}"><div class="panel-heading">${icon('grid')}组件库</div><p class="panel-caption">点击或拖入画布</p><div class="node-palette">${Object.keys(labels).map(type => `<button class="palette-item" data-action="add-node" data-type="${type}" draggable="true"><span class="node-icon ${type === 'tool' ? 'violet' : ''}">${icon(nodeIcons[type])}</span><span><strong>${labels[type]}</strong><span class="sub">${{start:'声明用户输入',agent:'复用角色与任务',tool:'执行目录工具',condition:'按数据分支',end:'输出最终结果'}[type]}</span></span></button>`).join('')}</div><div class="library-section">角色库 ${btn('new-role','新建','plus','ghost sm')}</div>${config().roles.map(role => `<button class="role-mini" data-action="role" data-id="${e(role.id)}"><span class="avatar">${e(role.name.slice(0,1))}</span>${e(role.name)}</button>`).join('')}<div class="library-foot">角色授权与 Agent 的工具开关共同控制内部调用。</div></aside><div class="canvas-wrap"><div class="canvas-tag"><strong>工作流画布</strong><span>${nodes().length} 节点 / ${config().workflow.edges.length} 连线</span></div>${ui.connecting ? `<div class="connect-hint">${ui.connect ? '点击目标节点' : '点击起点的右侧端口'}</div>` : ''}<div class="canvas" style="transform:translate(${vp.x}px,${vp.y}px) scale(${vp.zoom})"><svg class="edges-layer">${edgesView()}</svg>${nodes().map(n => {const p = position(n.id);return `<div class="node ${ui.node === n.id ? 'selected' : ''} ${ui.issues.some(issue => issue.node_id === n.id) ? 'issue' : ''}" data-node="${e(n.id)}" style="left:${p.x}px;top:${p.y}px"><span class="in-port"></span><div class="node-top"><span class="node-icon ${n.type === 'tool' ? 'violet' : n.type === 'end' ? 'teal' : ''}">${icon(nodeIcons[n.type])}</span><div class="grow"><div class="node-title">${e(n.name)}</div><div class="node-type">${labels[n.type]}${n.type === 'agent' ? ' · ' + n.operation : ''}</div></div></div><div class="node-body"><span>${e(n.type === 'agent' ? n.role_id : n.type === 'tool' ? n.tool_id : n.id)}</span><span>配置</span></div><button type="button" class="port" data-port="${e(n.id)}" aria-label="从${e(n.name)}连线"></button></div>`;}).join('')}</div><div class="canvas-controls">${btn('zoom-out','','minus','square', 'aria-label="缩小"')}<span class="zoom-label">${Math.round(vp.zoom*100)}%</span>${btn('zoom-in','','plus','square','aria-label="放大"')}${btn('fit','','fit','square','aria-label="适应画布"')}${btn('inspect','','panel','square','aria-label="配置面板"')}</div><span class="canvas-hint">拖动节点 / 空白处平移 / 滚轮缩放</span></div>${inspector()}</div><div class="workspace-footer"><span id="save-state"></span><span>正式配置 v1 · 布局独立保存</span></div><div id="save-errors"></div>${ui.issues.length ? issueList(ui.issues) : ''}${config().workflow.revision_regions.length ? notice('审核闭环已启用：先检查当前候选，再独立审核；修订共享原任务预算，只有获批对象可交付。') : ''}</section>`;
}
function inspector() {
  const n = node(), line = edge();
  let body = `<div class="inspector-empty">${icon('panel')}<p>选择节点或连线查看配置。</p></div>`;
  if (line) body = `${field('起点',select('edge:source',nodes().map(n=>({value:n.id,label:n.name})),line.source))}${field('终点',select('edge:target',nodes().map(n=>({value:n.id,label:n.name})),line.target))}${field('分支',select('edge:branch',['next','pass','revise','reject','feedback'],line.branch))}${btn('delete-edge','删除连线','trash','danger')}`;
  else if (n) {
    body = `<div class="inspector-tabs">${['config','inputs','output'].map(tab=>`<button class="inspector-tab ${ui.tab===tab?'active':''}" data-tab="${tab}">${{config:'基本配置',inputs:'输入映射',output:'输出结构'}[tab]}</button>`).join('')}</div>`;
    if (ui.tab === 'config') {
      body += field('节点名称',input('node:name',n.name)) + `<p class="help mono">${e(n.id)}</p>`;
      if (n.type === 'start') body += `${btn('inputs','管理输入字段','edit','soft')}${btn('schema','编辑输入 Schema','terminal','ghost sm',`data-id="${e(n.input_schema_id)}"`)}${btn('entry','设为入口','play','ghost sm')}`;
      if (n.type === 'agent') body += field('复用角色',select('node:role_id',config().roles.map(role=>({value:role.id,label:role.name})),n.role_id)) + `<div class="row wrap">${btn('role','编辑角色','users','sm',`data-id="${e(n.role_id)}"`)}${btn('new-role','新建角色','plus','ghost sm')}</div>` + field('操作',input('operation',n.operation,'disabled'),n.operation==='review'?'先程序检查，再调用独立审核模型；原始判断与证据会保留。':'按输出结构生成 JSON。') + field('本步骤任务',textarea('node:task',n.task)) + field('内部工具调用',select('node:tool_mode',['off','auto'],n.tool_mode),'auto 还需应用启用绑定、角色授权和剩余预算。');
      if (n.type === 'tool') {
        const tool = s.catalog.tools.find(tool => tool.tool_id === n.tool_id);
        body += field('目录工具',select('node:tool_id',s.catalog.tools.map(tool=>({value:tool.tool_id,label:tool.name})),n.tool_id)) + notice(tool.description) + `<p class="help">v${e(tool.version)} · 只读 · ${e(tool.supported_modes.join(' / '))}</p><h4>参数</h4>` + toolArguments(n,tool);
      }
      if (n.type === 'condition') body += field('判断值',refSelect('node:value_ref',n.value_ref)) + field('比较方式',input('operator',n.operator,'disabled')) + field('预期值（JSON 标量）',input('node:expected',JSON.stringify(n.expected))) + notice('pass 与 reject 分支由服务端按比较结果选择。');
      if (n.type === 'end') body += field('结束状态',select('node:outcome',['success','failure'],n.outcome)) + field('交付数据',refSelect('node:result_ref',n.result_ref)) + (n.delivery_region_id ? notice('批准交付区域：'+n.delivery_region_id+'（批准绑定区域）','warning'):'');
      body += `<div class="inspector-section">${btn('duplicate-node','复制节点','copy','sm')}${btn('delete-node','删除节点','trash','ghost danger sm')}</div>`;
    } else if (ui.tab === 'inputs') {
      if (n.type === 'agent') body += Object.entries(n.inputs).map(([key,ref])=>`<div class="input-card">${field(key,refSelect('mapping:'+key,ref))}${btn('delete-mapping','移除映射','trash','ghost sm',`data-key="${e(key)}"`)}</div>`).join('') + btn('add-mapping','添加输入映射','plus','soft');
      else if (n.type === 'tool') body += toolArguments(n,s.catalog.tools.find(tool=>tool.tool_id===n.tool_id));
      else if (n.type === 'start') body += btn('inputs','管理用户输入','edit','soft');
      else body += notice('数据引用在基本配置中设置。');
    } else {
      if (n.type === 'agent') body += n.operation==='review'?notice('平台固定输出：platform.review_result.v1。通过旧审核协议适配 pass / revise / reject，结果结构不可覆盖。'):field('输出 Schema',select('node:output_schema_id',Object.keys(config().schemas),n.output_schema_id)) + btn('schema','编辑输出 Schema','terminal','soft',`data-id="${e(n.output_schema_id)}"`);
      else if (n.type === 'start') body += btn('schema','编辑输入 Schema','terminal','soft',`data-id="${e(n.input_schema_id)}"`);
      else if (n.type === 'tool') body += notice('结果结构由服务端目录定义，页面只读。') + `<pre>${json(s.catalog.tools.find(tool=>tool.tool_id===n.tool_id).result_schema)}</pre>`;
      else body += notice('条件按分支继续；结束节点交付引用的值。');
    }
  }
  return `<aside class="inspector ${ui.inspect?'':'closed'}"><div class="inspector-head"><h3>${line?'连线配置':n?labels[n.type]+'节点':'属性面板'}</h3>${btn('inspect','','close','ghost square','aria-label="关闭配置面板"')}</div>${body}</aside>`;
}
function toolArguments(n,tool) {
  return Object.entries(tool.parameters_schema.properties).map(([key,schema])=>{
    const argument=n.arguments[key]; const literal=argument && argument.source==='literal';
    return `<div class="input-card">${field(key+' · '+schema.type,select('arg-mode:'+key,[{value:'literal',label:'固定 JSON 值'},{value:'ref',label:'引用工作流数据'},{value:'omit',label:'不提供'}],argument?(literal?'literal':'ref'):'omit'))}${argument?field(literal?'JSON 值':'数据来源',literal?textarea('arg-value:'+key,JSON.stringify(argument.value)):refSelect('arg-ref:'+key,argument)):''}<p class="help">${e(schema.description || (tool.parameters_schema.required.includes(key)?'必填参数；完整约束由服务端校验。':'可选参数'))}</p></div>`;
  }).join('');
}
function renderSave() {
  if (!active()) return;
  const channels = Object.entries(store.channels), saving=channels.some(([,c])=>c.pending), dirty=store.unsaved();
  const failed=channels.some(([,c])=>c.error);
  const target=$('#save-state'); if(target) target.innerHTML=`<span class="save-state ${failed?'save-failed':''}">${icon(failed?'alert':dirty?'clock':'check')}${failed?'保存失败 · 修改保留在页面':saving?'正在保存…':dirty?'有未保存修改':'已保存到服务端'} · 草稿 ${store.channels.config.version} / 布局 ${store.channels.layout.version}</span>`;
  const errors=channels.filter(([,c])=>c.error);
  const box=$('#save-errors'); if(box) box.innerHTML=errors.map(([kind,c])=>`<div class="notice error" role="alert"><strong>${kind==='config'?'草稿':'布局'}保存失败</strong> · ${e(c.error.message)}<p>当前修改仍保留在页面。请修正后重试，或导出配置后重新读取服务端。</p>${btn('retry-save','重试保存','save','sm')}${btn('export','导出当前配置','download','ghost sm')}${btn('reload','重新读取（放弃修改）','history','ghost sm')}${issueList(c.error.issues)}</div>`).join('');
}

function toolsView() {
  return `<section class="content-page"><div class="section-top"><div><h2>工具目录</h2><p class="page-description">服务端注册的固定版本工具。启用绑定后，分别配置角色授权和工具节点参数。</p></div></div><div class="stack">${s.catalog.tools.map(tool=>{
    const binding=config().tool_bindings.find(item=>item.tool_id===tool.tool_id);
    return `<article class="surface" data-tool="${e(tool.tool_id)}"><div class="row between wrap"><div class="row"><span class="node-icon violet">${icon('wrench')}</span><h3>${e(tool.name)}</h3><span class="badge">v${e(tool.version)}</span></div><label class="switch-row"><input type="checkbox" name="binding:${e(tool.tool_id)}" ${binding&&binding.enabled?'checked':''}>应用启用</label></div><p>${e(tool.description)}</p><p class="help mono">${e(tool.tool_id)} · ${e(tool.supported_modes.join(' / '))} · 只读</p>${tool.tool_id==='question_bank'?notice('固定分数题库模拟（mock-only），不是数据库查询；没有真实 handler。','warning'):notice('调用时执行服务端纯函数；结果以实际记录为准。')}<details><summary>参数与结果 Schema（只读）</summary><div class="schema-columns"><pre>${json(tool.parameters_schema)}</pre><pre>${json(tool.result_schema)}</pre></div></details><div class="row wrap">${btn('new-role','配置角色授权','users','ghost sm')}${btn('add-tool-node','添加工具节点','plus','soft sm',`data-id="${e(tool.tool_id)}"`)}</div></article>`;
  }).join('')}</div><div id="save-errors"></div><div id="save-state" class="workspace-footer"></div></section>`;
}
function sourceOptions() { return [{value:'draft',label:'当前草稿（冻结为预览快照）'},...active().revisions.map(r=>({value:r.id,label:`已保存版本 v${r.version} · ${r.mode==='live'?'真实':'模拟'}`}))]; }
function formControl(key,item,required) {
  const name='input:'+key, defaultValue=Object.hasOwn(ui.inputValues,key)?ui.inputValues[key]:'default' in item?item.default:'';
  const attrs=`${required?'required':''} ${'minimum' in item?'min="'+item.minimum+'"':''} ${'maximum' in item?'max="'+item.maximum+'"':''} ${'minLength' in item?'minlength="'+item.minLength+'"':''} ${'maxLength' in item?'maxlength="'+item.maxLength+'"':''}`;
  if (item.enum) return select(name,[...(!required?[{value:'',label:'不提供'}]:[]),...item.enum.map(v=>({value:v,label:String(v)}))],defaultValue,attrs);
  if (item.type==='boolean') return select(name,[...(!required?[{value:'',label:'不提供'}]:[]),'true','false'],String(defaultValue),attrs);
  if (item.type==='array'||item.type==='object') return textarea(name,Object.hasOwn(ui.inputValues,key)?defaultValue:defaultValue===''?'':JSON.stringify(defaultValue),attrs+' placeholder="JSON"');
  if (item.type==='number'||item.type==='integer') return input(name,defaultValue,attrs+` type="number" step="${item.type==='integer'?'1':'any'}"`);
  return textarea(name,defaultValue,attrs);
}
function useView() {
  let form;
  if (ui.sourcePhase==='loading') form=notice('正在读取所选来源…');
  else if(ui.sourcePhase==='error') form=notice('来源读取失败：'+ui.sourceError.message,'error')+btn('reload-source','重新读取来源','history','sm');
  else if(ui.sourcePhase==='ready') {
    const schema=inputSchema(ui.sourceConfig);
    form=`<form id="use-form"><h3>任务输入</h3>${Object.entries(schema.properties).map(([key,item])=>field((item.title||key)+(schema.required.includes(key)?' *':''),formControl(key,item,schema.required.includes(key)),item.description||'')).join('')}${field('运行模式',select('mode',modeOptions(),ui.mode,ui.source!=='draft'?'disabled':''),'真实接入需服务端明确授权、可用档案与累计额度。')}${ui.mode==='simulate'?field('服务端夹具',select('fixture',s.capabilities.fixtures.map(id=>({value:id,label:({schema_v1:'结构化输出示例',slow_schema_v1:'延迟 3 秒（取消与重连验证）',tools_learning_v1:'工具节点学习示例',invalid_json_v1:'无效 JSON（失败验证）',learning_pass_v1:'受控学习：直接通过',learning_revise_v1:'受控学习：18→15 修订通过',learning_exhaust_v1:'受控学习：修订耗尽',learning_reject_v1:'受控学习：独立审核拒绝'})[id]})),ui.fixture),'夹具只替换模型响应，图、工具授权和执行记录均由服务端处理。'):notice(s.capabilities.live_enabled?'将使用服务端实际模型档案。':'真实接入仍处于停止状态。','warning')}<div class="row wrap">${btn('preflight','检查运行条件','shield','soft')}<button class="btn primary" type="submit" ${ui.busy||ui.submission||(ui.mode==='live'&&!s.capabilities.live_enabled)?'disabled':''}>${icon('play')}${ui.busy?'正在提交…':'提交任务'}</button></div><p class="help">离开或刷新页面不会取消任务；取消后等待服务端确认。重试会使用原任务的快照和输入。</p></form>`;
  } else form=notice('请选择运行来源。');
  return `<section class="content-page"><div class="source-banner">${icon('versions')}运行绑定所选来源的不可变快照；草稿后续编辑不会改写历史结果。</div>${ui.issues.length?issueList(ui.issues):''}<div class="use-layout"><div class="surface">${field('运行来源',select('source',sourceOptions(),ui.source,ui.busy||ui.submission?'disabled':''))}${form}${ui.submission?notice('提交尚未确认。重试会复用原请求和幂等标识，避免重复创建任务。','warning')+btn('retry-submit','重试原提交','play','soft')+btn('abandon-submit','解除提交锁定','close','ghost sm'):''}</div><div id="run-panel" class="surface">${runPanel()}</div></div></section>`;
}
function sourceLabel(record,snapshot) { return record.revision_id ? `版本 v${snapshot.version}` : '草稿预览快照'; }
function reviewEvidence(candidates, checks, reviews, approvals) {
  if(!candidates.length)return '';
  return `<section class="review-evidence"><h3>候选、检查与独立审核</h3><p class="help">历史候选用于核对执行过程；最终回复只显示已确认交付的数据。</p>${candidates.map(candidate=>{
    const observed=checks.filter(check=>check.candidate_id===candidate.candidate_id), assessments=reviews.filter(review=>review.candidate_id===candidate.candidate_id), approval=approvals.find(item=>item.candidate_id===candidate.candidate_id);
    const delivered=approval&&ui.run.record.status==='completed'&&ui.run.record.approval_id===approval.approval_id;
    return `<article class="trace-card" data-candidate="${e(candidate.candidate_id)}"><div class="row between wrap"><strong>${candidate.revision===0?'初稿':'修订 '+candidate.revision} · ${e(candidate.region_id)}</strong><span class="badge ${delivered?'green':'orange'}">${delivered?'已批准并交付':approval?'有批准记录 · 未确认交付':'历史候选 · 未交付'}</span></div><p class="help mono">候选 ${e(candidate.candidate_id)}<br>执行 ${e(candidate.execution_id)}<br>SHA-256 ${e(candidate.candidate_hash)}</p>${observed.map(check=>`<div class="notice ${check.status==='passed'?'':check.status==='unknown'?'warning':'error'}"><strong>${e(check.rule_id)} · ${{passed:'通过',failed:'未通过',unknown:'未知'}[check.status]}</strong><p>实际合计 ${check.actual_sum===null?'未知':check.actual_sum} / 报告合计 ${e(JSON.stringify(check.reported_total))} / 上限 ${check.limit===null?'未知':check.limit} · ${check.required?'required':'可选'}</p><p class="help">${e(check.reason)} · ${e(check.rule_version)}</p></div>`).join('')}${assessments.map(review=>`<div class="notice ${review.verdict==='pass'?'':review.verdict==='reject'?'error':'warning'}"><strong>${review.attempt_id===null?'程序检查阻断，未调用独立审核模型':'已调用独立审核模型'} · ${e(review.verdict)}</strong><p>${e(review.feedback)}</p>${review.attempt_id!==null?`<p class="help mono">审核尝试 ${e(review.attempt_id)}</p><details><summary>三项判断、原文依据与实际工具引用</summary><pre>${json({review:review.review,tool_citations:review.tool_citations,review_execution_id:review.execution_id})}</pre></details>`:''}</div>`).join('')}<details><summary>候选内容（执行证据，非最终回复）</summary><pre>${json(candidate.data)}</pre></details>${approval?`<details><summary>不可变批准凭据</summary><pre>${json(approval)}</pre></details>`:''}</article>`;
  }).join('')}</section>`;
}
function runPanel() {
  if(ui.runPhase==='submitting')return `<div class="result-empty"><span class="spinner"></span><p>正在提交任务，等待服务端受理…</p></div>`;
  if(ui.runPhase==='loading') return `<div class="result-empty"><span class="spinner"></span><p>正在读取服务端执行记录…</p></div>`;
  if(ui.runPhase==='error') return notice('运行记录读取失败：'+ui.runError.message,'error')+btn('retry-run','重新读取','history','sm');
  if(!ui.run) return `<div class="result-empty"><span class="node-icon">${icon('play')}</span><h3>让流程开始工作</h3><p>填写左侧输入并提交，结果与工具证据将从服务端读取。</p></div>`;
  const {record:r,snapshot,executions,attempts,tools,candidates,checks,reviews,approvals,httpRequests}=ui.run;
  const completed=r.status==='completed';
  return `<div class="plan-header"><div class="row between wrap"><h3>任务结果</h3>${badge(r.status)}</div><p class="help">${e(sourceLabel(r,snapshot))} · ${e(r.mode)}${r.fixture_id?' · '+e(r.fixture_id):''}</p>${r.retry_of?`<p class="help mono">重试来源 ${e(r.retry_of)}</p>`:''}<p class="help">${e(ui.streamStatus)}${ui.runError?' · 最后已确认的状态':''} · 截止 ${when(r.deadline_at)}</p><p class="help mono">${e(r.run_id)}</p><p class="help mono">快照 ${e(snapshot.id)} · ${e(r.semantic_hash.slice(0,16))}</p></div><div class="metrics-strip"><div><strong>${r.model_attempts} / ${r.max_model_attempts}</strong><span>模型尝试</span></div><div><strong>${r.tool_calls} / ${r.max_tool_calls}</strong><span>工具调用</span></div><div><strong>${r.agent_steps}</strong><span>Agent 步骤</span></div><div><strong>${attempts.length&&attempts.every(a=>a.usage!==null)?e(JSON.stringify(attempts.map(a=>a.usage))):'未知'}</strong><span>模型用量</span></div><div><strong>${httpRequests.length}</strong><span>已记录 HTTP</span></div></div>${ui.runError?notice('进度读取失败：'+ui.runError.message+'。当前展示最后已确认的记录。','error')+btn('retry-run','重新读取','history','sm'):''}${ui.feed?.closed&&['accepted','running'].includes(r.status)?btn('retry-run','重新连接事件','history','sm'):''}${r.error?notice(r.error.code+' · '+r.error.message,'error'):''}${completed?`<h4>交付数据</h4><pre class="result-json">${json(r.output)}</pre>`:notice(['accepted','running'].includes(r.status)?'服务端正在执行；事件连接只读取进度，断开不会终止任务。':'本次任务未成功交付。',completed?'':'warning')}<div class="row wrap">${btn('export-run','导出执行证据','download','ghost sm')}${['accepted','running'].includes(r.status)?btn('cancel-run','取消任务','stop','ghost danger sm'):btn('rerun',ui.retrySubmission?'重发未确认的重试':'使用原快照重试','play','soft')}</div>${notice('逻辑尝试、已记录 HTTP 与供应商用量分别核对；未知用量不折算金额。P5 之前的任务没有 HTTP 记录。')}${reviewEvidence(candidates,checks,reviews,approvals)}<details open><summary>节点执行 · ${executions.length}</summary>${executions.map(ex=>`<article class="trace-card"><div class="row between"><strong>${e(ex.node_id)} · ${labels[ex.node_type]}</strong>${badge(ex.status)}</div>${ex.error?notice(ex.error.code+' · '+ex.error.message,'error'):''}<details><summary>输入 / 输出</summary><pre>${json({inputs:ex.inputs,output:ex.output})}</pre></details></article>`).join('')||'<p class="help">尚无节点记录。</p>'}</details><details open><summary>工具调用证据 · ${tools.length}</summary>${tools.map(call=>`<article class="trace-card" data-call="${e(call.call_id)}"><div class="row between wrap"><strong>${e(call.tool_id)} · v${e(call.version)}</strong>${badge(call.status)}</div><p class="help">${call.owner==='agent'?'Agent 内部调用':'显式工具节点'} · 节点 ${e(call.node_id)} · 角色 ${call.role_id===null?'无':e(call.role_id)} · ${e(call.mode)} · ${call.charged?'已计次':'未执行 / 未计次'}${call.outcome_unknown?' · 结果未知':''}</p><p class="help mono">${e(call.call_id)} / ${e(call.execution_id)}</p>${call.error?notice(call.error.code+' · '+call.error.message,'error'):''}<details open><summary>实际参数 / 结果 / 错误</summary><pre>${json({arguments:call.arguments,output:call.output,error:call.error})}</pre></details></article>`).join('')||'<p class="help">本次没有工具调用记录。</p>'}</details><details><summary>模型尝试 · ${attempts.length}</summary>${attempts.map(attempt=>`<div class="trace-card"><div class="row between"><strong>#${attempt.ordinal} · ${e(attempt.model_profile)} · ${"purpose" in attempt?(attempt.purpose==='review'?'独立审核':'生成'):'旧记录'}</strong>${badge(attempt.status)}</div><pre>${json(attempt)}</pre></div>`).join('')}</details><details><summary>已记录 HTTP · ${httpRequests.length}</summary><pre>${json(httpRequests)}</pre></details><details><summary>冻结配置与输入</summary><pre>${json({inputs:r.inputs,config:snapshot.config})}</pre></details>`;
}
function runsView() {
  if(ui.listPhase!=='ready')return `<section class="content-page">${ui.listPhase==='loading'?notice('正在读取运行列表…'):notice('运行列表读取失败：'+ui.listError.message,'error')+btn('refresh-runs','重新读取','history','sm')}</section>`;
  const runs=active().runs.filter(r=>ui.filter==='all'||r.status===ui.filter);
  return `<section class="content-page"><div class="section-top"><div><h2>运行记录</h2><p class="page-description">最近 100 个服务端任务。每次任务保留独立的来源和执行证据。</p></div>${btn('refresh-runs','刷新','history','sm')}</div>${field('状态筛选',select('filter',[{value:'all',label:'全部'},...['accepted','running','completed','failed','interrupted','cancelled'].map(v=>({value:v,label:statusNames[v]}))],ui.filter))}<div class="table-wrap"><table><thead><tr><th>任务</th><th>来源</th><th>状态</th><th>模型 / 工具 / 步骤</th><th>创建时间</th><th></th></tr></thead><tbody>${runs.map(r=>`<tr><td class="mono">${e(r.run_id.slice(0,8))}</td><td>${r.revision_id?'保存版本':'草稿快照'}</td><td>${badge(r.status)}</td><td>${r.model_attempts} / ${r.tool_calls} / ${r.agent_steps}</td><td>${when(r.created_at)}</td><td>${btn('run-detail','查看','external','ghost sm',`data-id="${r.run_id}"`)}</td></tr>`).join('')}</tbody></table></div>${!runs.length?notice('没有符合条件的运行记录。'):''}${ui.runPhase!=='empty'?`<div id="run-panel" class="surface run-detail">${runPanel()}</div>`:''}</section>`;
}
function versionsView() {
  if(ui.listPhase!=='ready')return `<section class="content-page">${ui.listPhase==='loading'?notice('正在读取版本列表…'):notice('版本列表读取失败：'+ui.listError.message,'error')+btn('refresh-runs','重新读取','history','sm')}</section>`;
  return `<section class="content-page"><div class="section-top"><div><h2>版本管理</h2><p class="page-description">保存时由服务端校验并冻结配置、权限、布局与编译计划。</p></div>${btn('save-version','保存版本','save','primary')}</div><div class="stack">${active().revisions.slice().reverse().map(r=>`<article class="surface"><div class="row between wrap"><div class="row"><h3>v${r.version}</h3><span class="badge">${r.mode==='live'?'真实':'模拟'}</span>${active().application.current_revision_id===r.id?'<span class="badge green">当前版本</span>':''}<span class="help">${when(r.created_at)}</span></div><div class="row wrap">${btn('revision-view','查看与比较','versions','sm',`data-id="${r.id}"`)}${btn('select-version','设为当前','check','ghost sm',`data-id="${r.id}"`)}${btn('restore-version','恢复至草稿','history','ghost sm',`data-id="${r.id}"`)}</div></div><p>${e(r.notes)}</p><p class="help mono">${e(r.semantic_hash)}</p></article>`).join('')||notice('还没有保存的版本。校验草稿后保存第一个版本。')}</div></section>`;
}
function render() {
  fieldSequence=0;
  let content;
  if(s.phase==='loading') content=`<section class="content-page"><div class="result-empty"><span class="spinner"></span><p>正在连接工作空间…</p></div></section>`;
  else if(s.phase==='error') content=`<section class="content-page">${notice('工作空间读取失败：'+s.error.message,'error')}${btn('reload-page','重新连接','history','soft')}</section>`;
  else if(ui.view==='apps'||!active()) content=appsView();
  else content=header()+({editor:editorView,use:useView,tools:toolsView,runs:runsView,versions:versionsView}[ui.view]());
  $('#app').innerHTML=shell(content); renderSave(); renderModal();
  if(ui.busy) $('#app').querySelectorAll('button,input,textarea,select').forEach(el=>el.disabled=true);
}

async function loadSource(source) {
  clearRun(); const generation=++ui.sourceGeneration;
  ui.source=source; ui.sourcePhase='loading'; ui.sourceConfig=null; ui.sourceError=null; ui.inputValues={}; syncURL(); render();
  try {
    if(source==='draft') {await store.flush(); if(generation!==ui.sourceGeneration)return; ui.sourceConfig=clone(config());}
    else {const revision=await api.revision(active().application.id,source); if(generation!==ui.sourceGeneration)return; ui.sourceConfig=revision.config; ui.mode=revision.plan.mode;}
    ui.sourcePhase='ready';
  } catch(error) {if(generation!==ui.sourceGeneration)return; ui.sourcePhase='error';ui.sourceError=error;}
  render();
}
function paintRun() {const panel=$('#run-panel');if(panel)panel.innerHTML=runPanel();}
async function loadRun(id, background=false) {
  ui.requestedRun=id;syncURL();
  const generation=background?ui.runGeneration:++ui.runGeneration, read=++ui.readSequence;
  if(!background){closeFeed();ui.runPhase='loading';ui.run=null;ui.runError=null;render();}
  try {
    const [record,snapshot,executions,attempts,tools,candidates,checks,reviews,approvals,httpRequests]=await Promise.all([api.run(id),api.snapshot(id),api.executions(id),api.attempts(id),api.tools(id),api.candidates(id),api.checks(id),api.reviews(id),api.approvals(id),api.httpRequests(id)]);
    if(generation!==ui.runGeneration||read!==ui.readSequence)return;
    if(record.application_id!==active().application.id) throw new Error('任务不属于当前应用。');
    ui.run={record,snapshot,executions,attempts,tools,candidates,checks,reviews,approvals,httpRequests};ui.runPhase='ready';ui.runError=null;
    if(['accepted','running'].includes(record.status)) {
      if(!ui.feed)ui.feed=new RunEvents(id,record.sequence,()=>generation===ui.runGeneration?loadRun(id,true):undefined,status=>{if(generation===ui.runGeneration){ui.streamStatus=status;paintRun();}});
    } else {closeFeed();ui.streamStatus='记录已提交';}
    syncURL();paintRun();
    if(!['accepted','running'].includes(record.status)){await store.refreshLists();if(generation===ui.runGeneration&&ui.view==='runs')render();}
  } catch(error){
    if(generation!==ui.runGeneration||read!==ui.readSequence)return;
    ui.runError=error;
    if(background&&ui.run){ui.runPhase='ready';paintRun();}
    else {closeFeed();ui.runPhase='error';ui.run=null;render();}
  }
}
function modeOptions() {return [{value:'simulate',label:'服务端模拟'},{value:'live',label:s.capabilities.live_enabled?'真实供应商':'真实供应商（已停止）'}];}
function selectedSource() {return ui.source==='draft'?{kind:'draft',edit_version:store.channels.config.version}:{kind:'revision',revision_id:ui.source};}
async function showBudgets() {
  const accounts=await api.budgets(), changes=await Promise.all(accounts.map(a=>api.budgetChanges(a.id)));
  modal('budgets',{accounts,changes});
}

function modal(type, data={}) { ui.modal={type,...data}; renderModal(); }
function renderModal() {
  const root=$('#modal-root'); if(!ui.modal){root.innerHTML='';return;}
  const m=ui.modal;let title,body,submit='保存',wide=false;
  if(m.type==='new') {
    title='新建应用';submit='创建应用';
    body=field('应用名称',input('name','我的工作流','required maxlength="200"'))+field('从模板开始',select('template',s.templates.map(t=>({value:t.id,label:t.name})),'blank'))+notice('模板由服务端提供。完整学习模板支持直接通过、修订通过、耗尽和拒绝四条服务端受控验证路径。');
  } else if(m.type==='rename'||m.type==='copy-app') {
    title=m.type==='rename'?'应用设置':'复制应用';
    body=field('名称',input('name',m.type==='rename'?active().application.name:m.application.name+' · 副本','required'));
    if(m.type==='rename')body+=field('说明',textarea('description',active().application.description));
  } else if(m.type==='delete-app') {
    title='删除应用';submit='删除应用';body=notice(`删除「${m.application.name}」后将不再出现在列表中。已有记录保留在服务端，当前没有恢复入口。`,'warning');
  } else if(m.type==='role') {
    const r=m.role;title=m.isNew?'新建角色':'编辑角色';
    body=field('角色名称',input('name',r.name,'required'))+field('模型配置',select('model_profile',s.profiles.map(p=>({value:p.id,label:p.id+' · '+(p.mode==='live'?'真实':'模拟')+(p.configured?'':' · 未配置')})),r.model_profile),'这里只显示服务端公开的配置名称，不包含密钥。')+field('角色提示词',textarea('prompt',r.prompt,'required'))+field('上下文字符上限',input('max_context_chars',r.max_context_chars,'type="number" min="1" required'))+`<h4>允许内部调用的工具</h4>${s.catalog.tools.map(t=>`<label class="switch-row"><input type="checkbox" name="allowed_tools" value="${e(t.tool_id)}" ${r.allowed_tools.includes(t.tool_id)?'checked':''}>${e(t.name)} · v${e(t.version)}</label>`).join('')}<p class="help">应用启用绑定且节点 tool_mode=auto 才可见这些工具。多个 Agent 可复用同一个角色。</p>${!m.isNew?btn('delete-role','删除角色','trash','ghost danger sm',`data-id="${e(r.id)}"`):''}`;
  } else if(m.type==='settings') {
    title='运行设置';const ex=config().execution;
    body=btn('budgets','查看累计额度','shield','soft')+Object.entries({max_model_attempts:'模型尝试预算',max_tool_calls:'工具调用预算',timeout_seconds:'任务超时（秒）',tool_timeout_seconds:'单工具超时（秒）',protocol_retries:'协议重试次数'}).map(([key,label])=>field(label,input(key,ex[key],`type="number" required min="${key==='max_tool_calls'||key==='protocol_retries'?0:1}"`))).join('')+`<label class="switch-row"><input type="checkbox" name="require_approval" ${ex.require_approval?'checked':''}>交付需要当前精确候选的独立审核批准</label>`+config().workflow.revision_regions.map(region=>field(region.id+' · 最多修订次数',input('region:'+region.id,region.max_revisions,'type="number" min="0" max="3" required'))).join('')+field('修订区域（完整 JSON）',textarea('regions',JSON.stringify(config().workflow.revision_regions,null,2)), '声明候选、审核、路由、修订、反馈边与 required 检查。普通反馈环不允许绕过区域。');
  } else if(m.type==='schema') {
    title='编辑 Schema · '+m.id;wide=true;
    body=field('封闭对象 JSON Schema',textarea('schema',JSON.stringify(config().schemas[m.id],null,2),'rows="20" required'))+notice('对象需包含 properties、required 与 additionalProperties:false；支持范围由正式契约校验。工具目录的 Schema 不可编辑。');
  } else if(m.type==='inputs') {
    title='管理输入字段';wide=true;submit='完成';const schema=inputSchema(config());
    body=Object.entries(schema.properties).map(([key,item])=>`<div class="input-card row between"><div><strong>${e(item.title||key)}</strong><p class="help mono">${e(key)} · ${item.type} · ${schema.required.includes(key)?'必填':'可选'}</p><pre>${json(item)}</pre></div><div class="stack">${btn('edit-input','编辑','edit','sm',`data-key="${e(key)}"`)}${btn('delete-input','删除','trash','ghost danger sm',`data-key="${e(key)}"`)}</div></div>`).join('')+btn('add-input','添加字段','plus','soft')+btn('schema','编辑完整 Schema','terminal','ghost sm',`data-id="${e(config().workflow.nodes.find(n=>n.id===config().workflow.entry_node).input_schema_id)}"`);
  } else if(m.type==='input-field') {
    title=m.key?'编辑输入字段':'添加输入字段';const item=m.item;
    body=field('字段键',input('key',m.key||'','required pattern="[A-Za-z_][A-Za-z0-9_]*" '+(m.key?'readonly':'')))+field('显示名称',input('title',item.title||'','required'))+field('类型',select('type',['string','integer','number','boolean','array','object'],item.type))+field('约束、默认值与枚举（JSON 对象）',textarea('constraints',JSON.stringify(Object.fromEntries(Object.entries(item).filter(([key])=>!['type','title'].includes(key))),null,2),'required'))+`<label class="switch-row"><input type="checkbox" name="required" ${m.required?'checked':''}>必填</label><p class="help">复杂结构、范围、enum、default 均按 JSON Schema 编辑；变更类型时请同步约束。字段键固定以保护已有引用。</p>`;
  } else if(m.type==='mapping') {
    title='添加输入映射';body=field('传入任务的字段名',input('key','','required'))+field('数据来源',refSelect('reference',{source:'input',path:[]},'required'));
  } else if(m.type==='edge') {
    title='添加连线';body=field('起点',select('source',nodes().map(n=>({value:n.id,label:n.name})),ui.node||nodes()[0].id))+field('终点',select('target',nodes().map(n=>({value:n.id,label:n.name})),nodes()[nodes().length-1].id))+field('分支',select('branch',['next','pass','revise','reject','feedback'],'next'));
  } else if(m.type==='budgets') {
    title='累计额度';submit=null;wide=true;
    body=notice('每次受理先记账。失败、取消、超时或结果未知均不退还；额度调整不会清零消耗，也不会开启真实调用。')+m.accounts.map((a,i)=>`<article class="trace-card" data-budget="${e(a.id)}"><div class="row between"><h3>${a.id==='live'?'真实接入':'服务端模拟'}</h3>${btn('budget-edit','调整上限','edit','sm',`data-id="${e(a.id)}"`)}</div><p>模型 ${a.model_used} / ${a.model_limit} · 工具 ${a.tool_used} / ${a.tool_limit}</p><details><summary>调整记录 · ${m.changes[i].length}</summary><pre>${json(m.changes[i])}</pre></details></article>`).join('');
  } else if(m.type==='budget-edit') {
    title='调整累计上限 · '+m.account.id;const a=m.account;
    body=notice(`已受理：模型 ${a.model_used} 次，工具 ${a.tool_used} 次。请输入累计总上限。`)+field('模型累计上限',input('model_limit',a.model_limit,`type="number" min="${a.model_used}" max="1000000000" required`))+field('工具累计上限',input('tool_limit',a.tool_limit,`type="number" min="${a.tool_used}" max="1000000000" required`))+field('调整依据',textarea('authorization','','required maxlength="1000"'),'记录本次调整理由或授权编号，请勿填写密钥。');
  } else if(m.type==='save-version') {
    title='保存不可变版本';submit='校验并保存';body=field('编译模式',select('mode',modeOptions(),ui.mode),'模式随版本冻结；保存版本不会调用模型。')+field('版本说明',textarea('notes','','maxlength="4000"'))+notice('先保存草稿和布局，再由服务端编译。校验失败时不会创建版本。');
  } else if(m.type==='revision') {
    title='版本 v'+m.revision.version+' · 与草稿比较';submit=null;wide=true;
    const changed=JSON.stringify(m.revision.config)!==JSON.stringify(config());
    body=notice(changed?'此版本与当前草稿不同。':'此版本与当前草稿配置相同。')+`<div class="schema-columns"><section><h4>保存版本（只读）</h4><pre>${json(m.revision.config)}</pre></section><section><h4>当前草稿</h4><pre>${json(config())}</pre></section></div>`;
  } else if(m.type==='restore') {
    title='恢复版本至草稿';submit='恢复草稿';body=notice('将保存版本的配置和布局复制为新的草稿修订。已有版本和运行快照保留。','warning');
  } else if(m.type==='reload') {
    title='重新读取服务端';submit='放弃修改并读取';body=notice('尚未保存的页面修改将被放弃。可先关闭此窗口并导出当前配置。','warning');
  } else if(m.type==='help') {
    title='工作台使用指南';submit=null;
    body=`<div class="stack">${notice('新建应用 → 配置输入和角色 → 添加节点与连线 → 设置输入映射 → 校验 → 保存版本 → 使用应用。')}${notice('工具示例请选择「工具节点示例」模板及 tools_learning_v1 夹具。question_bank 是固定模拟题库，sum_minutes 执行服务端纯函数。')}${notice('本阶段支持 start / agent(generate、review) / tool / condition / end。完整学习模板已支持检查、独立审核、有限修订和精确批准交付；已支持取消确认、原快照重试和事件重连；真实接入默认停止。','warning')}${btn('export','导出当前正式配置','download','soft',active()?'':'disabled')}<a href="/docs" target="_blank" rel="noopener">查看服务接口</a></div>`;
  }
  root.innerHTML=`<div class="modal-backdrop"><section class="modal ${wide?'wide':''}" role="dialog" aria-modal="true" aria-labelledby="dialog-title"><form id="dialog-form"><header class="modal-head"><h2 id="dialog-title">${e(title)}</h2>${btn('close-modal','','close','ghost square','aria-label="关闭窗口"')}</header><div class="modal-body">${body}<div id="dialog-error">${m.error?issueList(m.error):''}</div></div><footer class="modal-footer">${btn('close-modal',submit?'取消':'关闭',null)}${submit?`<button class="btn primary" type="submit" ${ui.busy?'disabled':''}>${e(submit)}</button>`:''}</footer></form></section></div>`;
  if(m.formValues)for(const control of $('#dialog-form').elements){if(control.name){const values=m.formValues.filter(([key])=>key===control.name).map(([,value])=>value);if(control.type==='checkbox')control.checked=values.includes(control.value);else if(values.length)control.value=values[0];}}
  if(ui.busy)root.querySelectorAll('input,textarea,select,button').forEach(control=>control.disabled=true);
}

async function saveDialog(form) {
  const m=ui.modal, data=new FormData(form), value=key=>data.get(key);
  if(m.type==='new') {
    const application=clone(s.templates.find(t=>t.id===value('template')).application);application.name=value('name');
    const created=await api.create(application);ui.modal=null;await openApp(created.id);return;
  } else if(m.type==='rename') {active().application=await api.metadata(active().application.id,{name:value('name'),description:value('description')});}
  else if(m.type==='copy-app') {const copy=await api.copy(m.application.id,value('name'));ui.modal=null;await openApp(copy.id);return;}
  else if(m.type==='delete-app') {await api.delete(m.application.id);if(active()&&active().application.id===m.application.id){s.active=null;store.channels={};}ui.modal=null;await navigate('apps');return;}
  else if(m.type==='role') {
    const role={id:m.role.id,name:value('name'),model_profile:value('model_profile'),prompt:value('prompt'),max_context_chars:Number(value('max_context_chars')),allowed_tools:data.getAll('allowed_tools')};
    store.edit(c=>{if(m.isNew)c.roles.push(role);else c.roles[c.roles.findIndex(r=>r.id===role.id)]=role;});
  } else if(m.type==='settings') {
    const regions=JSON.parse(value('regions'));if(!Array.isArray(regions))throw new Error('修订区域必须是 JSON 数组。');for(const region of regions){const control=form.elements.namedItem('region:'+region.id);if(control)region.max_revisions=Number(control.value);}
    store.edit(c=>{for(const key of ['max_model_attempts','max_tool_calls','timeout_seconds','tool_timeout_seconds','protocol_retries'])c.execution[key]=Number(value(key));c.execution.require_approval=data.has('require_approval');c.workflow.revision_regions=regions;});
  } else if(m.type==='schema') {
    const schema=JSON.parse(value('schema'));checkObjectSchema(schema);
    store.edit(c=>c.schemas[m.id]=schema);
  } else if(m.type==='inputs') { /* The individual field edits already entered the draft. */ }
  else if(m.type==='input-field') {
    const item={...JSON.parse(value('constraints')),type:value('type'),title:value('title')};
    if(item.type==='object')checkObjectSchema(item);
    if(item.type==='array'&&(!item.items||!Number.isInteger(item.maxItems)))throw new Error('数组需声明 items 与整数 maxItems。');
    const key=value('key');if(!m.key&&Object.hasOwn(inputSchema(config()).properties,key))throw new Error('字段键已存在。');
    store.edit(c=>{const schema=inputSchema(c);schema.properties[key]=item;schema.required=schema.required.filter(k=>k!==key);if(data.has('required'))schema.required.push(key);});
    ui.modal={type:'inputs'};render();return;
  } else if(m.type==='mapping') {
    if(Object.hasOwn(node().inputs,value('key')))throw new Error('映射字段已存在。');
    store.edit(()=>node().inputs[value('key')]=JSON.parse(value('reference')));
  } else if(m.type==='edge') {store.edit(c=>c.workflow.edges.push({id:uid('edge'),source:value('source'),target:value('target'),branch:value('branch')}));}
  else if(m.type==='budget-edit') {await api.updateBudget(m.account.id,{edit_version:m.account.edit_version,model_limit:Number(value('model_limit')),tool_limit:Number(value('tool_limit')),authorization:value('authorization')});await showBudgets();return;}
  else if(m.type==='save-version') {await store.flush();await api.saveRevision(active().application.id,store.channels.config.version,value('notes'),value('mode'));await store.refreshLists();toast('版本已保存到服务端。');}
  else if(m.type==='restore') {
    for(const channel of Object.values(store.channels))clearTimeout(channel.timer);
    await Promise.allSettled(Object.values(store.channels).map(c=>c.pending));
    await api.restore(active().application.id,m.id,store.channels.config.version);
    for(const channel of Object.values(store.channels)){channel.saved=channel.seq;channel.error=null;}
    ui.modal=null;await openApp(active().application.id);return;
  }
  else if(m.type==='reload') {
    const id=active().application.id;await Promise.allSettled(Object.values(store.channels).map(c=>c.pending));
    for(const channel of Object.values(store.channels)){clearTimeout(channel.timer);channel.saved=channel.seq;channel.error=null;}
    ui.modal=null;await openApp(id);return;
  }
  ui.modal=null;ui.issues=[];render();
}
function checkObjectSchema(schema) {
  if(schema.type!=='object'||!schema.properties||!Array.isArray(schema.required)||schema.additionalProperties!==false)throw new Error('对象 Schema 必须声明 properties、required 和 additionalProperties:false。');
}
function roleDialog(id) {
  const isNew=id===null;
  modal('role',{isNew,role:clone(isNew?{id:uid('role'),name:'新角色',model_profile:'default',prompt:'按任务与输出 Schema 返回结构化 JSON。',max_context_chars:24000,allowed_tools:[]}:config().roles.find(role=>role.id===id))});
}
function download(value,name) {
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
  const a=document.createElement('a');a.href=url;a.download=name;a.click();URL.revokeObjectURL(url);
}
function add(type, at=null, toolId=null) {
  let added;store.edit(c=>{added=addNode(c,type,s.catalog);if(toolId){added.tool_id=toolId;added.arguments={};const t=s.catalog.tools.find(t=>t.tool_id===toolId);if(!c.tool_bindings.some(b=>b.tool_id===toolId))c.tool_bindings.push({tool_id:toolId,version:t.version,enabled:true});}});
  store.edit(layout=>layout.nodes[added.id]=at||{x:110+(nodes().length%3)*230,y:150+Math.floor(nodes().length/3)*150},'layout');
  ui.node=added.id;ui.edge=null;ui.inspect=true;ui.palette=false;ui.view='editor';render();
}
function locate(issue) {
  ui.modal=null;ui.view='editor';ui.inspect=true;
  const parts=issue.field_path.split('/').filter(Boolean), ni=parts.indexOf('nodes'), ei=parts.indexOf('edges'), ri=parts.indexOf('roles');
  const nodeId=issue.node_id||(ni>=0&&nodes()[Number(parts[ni+1])]?nodes()[Number(parts[ni+1])].id:null);
  if(nodeId){ui.node=nodeId;ui.edge=null;ui.tab=parts.includes('inputs')?'inputs':parts.includes('output_schema_id')?'output':'config';}
  else if(issue.edge_id||ei>=0){ui.edge=issue.edge_id||config().workflow.edges[Number(parts[ei+1])].id;ui.node=null;}
  else if(ri>=0){roleDialog(config().roles[Number(parts[ri+1])].id);}
  else if(parts.includes('execution')||parts.includes('revision_regions'))modal('settings');
  else if(parts.includes('schemas')){const id=parts[parts.indexOf('schemas')+1];if(Object.hasOwn(config().schemas,id))modal('schema',{id});}
  render();
  const target=$('.inspector');if(target)target.scrollIntoView({block:'nearest'});
}

async function submitRun(form, retry=false) {
  if(!retry) {
    clearRun();ui.issues=[];ui.runPhase='submitting';syncURL();render();
    await store.flush();
    const inputs=parseForm(form,inputSchema(ui.sourceConfig));
    if(ui.mode==='simulate')ui.fixture=form.elements.fixture.value;
    ui.submission={key:crypto.randomUUID(),body:{application_id:active().application.id,
      source:ui.source==='draft'?{kind:'draft',edit_version:store.channels.config.version}:{kind:'revision',revision_id:ui.source},
      mode:ui.mode,fixture_id:ui.mode==='simulate'?ui.fixture:null,inputs}};
  }
  let accepted;
  try {accepted=await api.submit(ui.submission.body,ui.submission.key);}
  catch(error){if(error instanceof APIError&&error.status>=400&&error.status<500)ui.submission=null;throw error;}
  ui.submission=null;clearRun();await loadRun(accepted.run_id);toast('任务已由服务端受理。');
}
async function action(name, el) {
  const id=el.dataset.id;
  switch(name) {
    case 'new':modal('new');break;
    case 'open':await openApp(id);break;
    case 'rename':modal('rename');break;
    case 'copy-app':case 'delete-app':modal(name,{application:s.applications.find(a=>a.id===id)});break;
    case 'close-modal':ui.modal=null;renderModal();break;
    case 'help':modal('help');break;
    case 'new-role':roleDialog(null);break;
    case 'role':roleDialog(id);break;
    case 'delete-role':
      if(nodes().some(n=>n.type==='agent'&&n.role_id===id))throw new Error('角色仍被节点引用；请先为这些节点选择其他角色。');
      store.edit(c=>c.roles=c.roles.filter(role=>role.id!==id));ui.modal=null;render();break;
    case 'settings':modal('settings');break;
    case 'budgets':await showBudgets();break;
    case 'budget-edit':modal('budget-edit',{account:ui.modal.accounts.find(a=>a.id===id)});break;
    case 'preflight':await store.flush();{const result=await api.preflight(active().application.id,selectedSource(),ui.mode);toast('运行条件通过；模型累计 '+result.budget_account.model_used+' / '+result.budget_account.model_limit+'。');}break;
    case 'cancel-run':{const run=ui.run.record;await api.cancel(run.run_id);await loadRun(run.run_id);toast('已读取服务端确认的任务终态。');break;}
    case 'rerun':{const original=ui.run.record.run_id;if(!ui.retrySubmission)ui.retrySubmission={original,key:crypto.randomUUID()};const pending=ui.retrySubmission;try{const accepted=await api.retry(pending.original,pending.key);ui.retrySubmission=null;clearRun();await loadRun(accepted.run_id);toast('新任务已受理，沿用原快照与输入。');}catch(error){if(error instanceof APIError&&error.status>=400&&error.status<500)ui.retrySubmission=null;throw error;}break;}
    case 'schema':modal('schema',{id});break;
    case 'inputs':modal('inputs');break;
    case 'add-input':modal('input-field',{key:null,item:{type:'string',title:'',minLength:1},required:true});break;
    case 'edit-input':{const key=el.dataset.key;modal('input-field',{key,item:clone(inputSchema(config()).properties[key]),required:inputSchema(config()).required.includes(key)});break;}
    case 'delete-input':store.edit(c=>{const schema=inputSchema(c);delete schema.properties[el.dataset.key];schema.required=schema.required.filter(k=>k!==el.dataset.key);});render();break;
    case 'entry':mutate(c=>c.workflow.entry_node=node().id);break;
    case 'add-mapping':modal('mapping');break;
    case 'delete-mapping':mutate(()=>delete node().inputs[el.dataset.key]);break;
    case 'add-node':add(el.dataset.type);break;
    case 'add-tool-node':add('tool',null,id);break;
    case 'duplicate-node':{
      const copy=clone(node()),p=position(copy.id);copy.id=uid(copy.type);copy.name+=' · 副本';
      store.edit(c=>c.workflow.nodes.push(copy));store.edit(l=>l.nodes[copy.id]={x:p.x+40,y:p.y+140},'layout');ui.node=copy.id;render();break;
    }
    case 'delete-node':{
      const selected=node();if(selected.id===config().workflow.entry_node)throw new Error('入口节点不能删除；请先为其他开始节点设置入口。');
      store.edit(c=>{c.workflow.nodes=c.workflow.nodes.filter(n=>n.id!==selected.id);c.workflow.edges=c.workflow.edges.filter(line=>line.source!==selected.id&&line.target!==selected.id);});
      store.edit(l=>delete l.nodes[selected.id],'layout');ui.node=null;render();break;
    }
    case 'delete-edge':mutate(c=>c.workflow.edges=c.workflow.edges.filter(line=>line.id!==ui.edge));ui.edge=null;render();break;
    case 'add-edge':modal('edge');break;
    case 'connect':ui.connecting=!ui.connecting;ui.connect=null;render();break;
    case 'palette':ui.palette=!ui.palette;render();break;
    case 'inspect':ui.inspect=!ui.inspect;render();break;
    case 'undo':case 'redo':store.undo(name==='redo');render();break;
    case 'zoom-in':case 'zoom-out':mutate(l=>l.viewport.zoom=Math.min(1.6,Math.max(.25,l.viewport.zoom+(name==='zoom-in'?.1:-.1))),'layout');break;
    case 'fit':fit();break;
    case 'validate':await store.flush();await api.validate(active().application.id,ui.mode);ui.issues=[];toast('服务端校验通过。');render();break;
    case 'save-version':modal('save-version');break;
    case 'select-version':await store.flush();await api.selectRevision(active().application.id,id);await store.refreshLists();render();break;
    case 'restore-version':modal('restore',{id});break;
    case 'revision-view':modal('revision',{revision:await api.revision(active().application.id,id)});break;
    case 'test':await navigate('use');break;
    case 'refresh-runs':await loadLists();break;
    case 'run-detail':await loadRun(id);break;
    case 'retry-run':if(ui.requestedRun)await loadRun(ui.requestedRun);break;
    case 'reload-source':await loadSource(ui.source);break;
    case 'retry-submit':await submitRun(null,true);break;
    case 'abandon-submit':ui.submission=null;toast('提交锁已解除。请先在运行记录中核对是否已受理，避免重复提交。',true);render();break;
    case 'retry-save':await store.flush();render();break;
    case 'reload':modal('reload');break;
    case 'reload-page':location.reload();break;
    case 'locate':locate(JSON.parse(el.dataset.issue));break;
    case 'import':$('#import-file').click();break;
    case 'export':download({format_version:'1',kind:'agent-harness-workflow-app',application:{name:active().application.name,description:active().application.description,config:config(),editor_layout:active().layout}},'workflow-app.json');break;
    case 'export-run':download(ui.run,'run-'+ui.run.record.run_id+'.json');break;
  }
}
function fit() {
  const wrap=$('.canvas-wrap'),points=nodes().map(n=>position(n.id));
  const left=Math.min(...points.map(p=>p.x)),top=Math.min(...points.map(p=>p.y)),right=Math.max(...points.map(p=>p.x+194)),bottom=Math.max(...points.map(p=>p.y+108));
  const zoom=Math.max(.25,Math.min(1,(wrap.clientWidth-70)/(right-left),(wrap.clientHeight-120)/(bottom-top)));
  mutate(l=>l.viewport={x:35-left*zoom,y:65-top*zoom,zoom},'layout');
}
async function perform(fn) {
  ui.busy=true;render();
  try {await fn();} catch(error) {showError(error);}
  finally {ui.busy=false;render();}
}
document.addEventListener('click',async event=>{
  if(ui.busy||ui.suppressClick){ui.suppressClick=false;return;}
  const el=event.target.closest('[data-action],[data-view],[data-tab],[data-port],[data-node],[data-edge]');if(!el)return;
  try {
    if(el.dataset.action) {
      const name=el.dataset.action;
      if(['open','validate','select-version','revision-view','test','refresh-runs','run-detail','retry-run','reload-source','retry-submit','retry-save','budgets','budget-edit','preflight','cancel-run','rerun'].includes(name))await perform(()=>action(name,el));
      else await action(name,el);
    } else if(el.dataset.view) {await perform(()=>navigate(el.dataset.view));}
    else if(el.dataset.tab){ui.tab=el.dataset.tab;render();}
    else if(el.dataset.port){ui.connecting=true;ui.connect=el.dataset.port;render();}
    else if(el.dataset.node){
      if(ui.connecting&&ui.connect){const source=ui.connect,target=el.dataset.node;store.edit(c=>c.workflow.edges.push({id:uid('edge'),source,target,branch:'next'}));ui.connect=null;ui.connecting=false;}
      ui.node=el.dataset.node;ui.edge=null;ui.inspect=true;render();
    } else if(el.dataset.edge){ui.edge=el.dataset.edge;ui.node=null;ui.inspect=true;render();}
  }catch(error){showError(error);}
});
document.addEventListener('submit',event=>{
  if(!['dialog-form','use-form'].includes(event.target.id))return;
  event.preventDefault();if(ui.busy)return;
  const form=event.target;
  if(form.id==='dialog-form')ui.modal.formValues=[...new FormData(form)];
  // Capture the actual form before the busy render replaces its DOM.
  perform(()=>form.id==='dialog-form'?saveDialog(form):submitRun(form));
});
document.addEventListener('change',async event=>{
  const el=event.target,name=el.name;
  if(el.id==='import-file') {
    if(!el.files.length)return;
    const file=el.files[0];el.value='';
    await perform(async()=>{
      if(active())await store.flush();
      const payload=JSON.parse(await file.text());
      if(payload.kind!=='agent-harness-workflow-app'||payload.format_version!=='1')throw new Error('请选择正式 v1 应用 JSON。旧演示数据迁移待 P6，当前不会自动改写。');
      const created=await api.create(payload.application);await openApp(created.id);
    });return;
  }
  if(ui.busy||el.closest('#dialog-form'))return;
  try {
    if(name==='source'){await perform(()=>loadSource(el.value));return;}
    if(name==='filter'){ui.filter=el.value;render();return;}
    if(name==='mode'){ui.mode=el.value;ui.issues=[];render();return;}
    if(name==='fixture'){ui.fixture=el.value;return;}
    if(name==='search'){ui.search=el.value;render();return;}
    if(el.closest('#use-form')){if(name.startsWith('input:'))ui.inputValues[name.slice(6)]=el.value;return;}
    const [kind,...rest]=name.split(':'),key=rest.join(':');
    if(kind==='node') {
      let value=el.value;
      if(['value_ref','result_ref'].includes(key))value=JSON.parse(value);
      if(key==='expected'){value=JSON.parse(value);if(value!==null&&typeof value==='object')throw new Error('条件预期值必须是 JSON 标量。');}
      mutate(()=>{node()[key]=value;if(key==='tool_id')node().arguments={};});
    } else if(kind==='edge')mutate(()=>edge()[key]=el.value);
    else if(kind==='mapping')mutate(()=>node().inputs[key]=JSON.parse(el.value));
    else if(kind==='arg-mode')mutate(()=>{if(el.value==='omit')delete node().arguments[key];else node().arguments[key]=el.value==='literal'?{source:'literal',value:null}:{source:'input',path:[]};});
    else if(kind==='arg-value') {const value=JSON.parse(el.value);mutate(()=>node().arguments[key]={source:'literal',value});}
    else if(kind==='arg-ref') {const value=JSON.parse(el.value);mutate(()=>node().arguments[key]=value);}
    else if(kind==='binding')mutate(c=>{const binding=c.tool_bindings.find(b=>b.tool_id===key);if(binding)binding.enabled=el.checked;else c.tool_bindings.push({tool_id:key,version:s.catalog.tools.find(t=>t.tool_id===key).version,enabled:el.checked});});
  } catch(error){showError(error);}
});
document.addEventListener('input',event=>{
  const el=event.target;
  if(el.closest('#use-form')&&el.name.startsWith('input:'))ui.inputValues[el.name.slice(6)]=el.value;
});
document.addEventListener('pointerdown',event=>{
  if(ui.busy||event.button!==0||event.target.closest('button,input,select,textarea,path'))return;
  const wrap=event.target.closest('.canvas-wrap');if(!wrap)return;
  const selected=event.target.closest('[data-node]');
  const kind=selected?'node':'pan',id=selected?selected.dataset.node:null;
  drag={kind,id,x:event.clientX,y:event.clientY,start:clone(kind==='node'?position(id):active().layout.viewport),layout:clone(active().layout),moved:false};
  wrap.setPointerCapture(event.pointerId);
});
document.addEventListener('pointermove',event=>{
  if(!drag)return;const dx=event.clientX-drag.x,dy=event.clientY-drag.y;
  if(Math.abs(dx)+Math.abs(dy)<3&&!drag.moved)return;
  drag.moved=true;
  if(drag.kind==='node') {
    const zoom=active().layout.viewport.zoom;active().layout.nodes[drag.id]={x:Math.max(0,drag.start.x+dx/zoom),y:Math.max(0,drag.start.y+dy/zoom)};
    const el=$(`[data-node="${drag.id}"]`),p=position(drag.id);el.style.left=p.x+'px';el.style.top=p.y+'px';$('.edges-layer').innerHTML=edgesView();
  } else {const vp=active().layout.viewport;vp.x=drag.start.x+dx;vp.y=drag.start.y+dy;$('.canvas').style.transform=`translate(${vp.x}px,${vp.y}px) scale(${vp.zoom})`;}
});
function finishDrag(cancelled=false) {
  if(!drag)return;
  const completed=drag;drag=null;
  if(completed.moved){const layout=clone(active().layout);active().layout=completed.layout;if(!cancelled)store.edit(l=>Object.assign(l,layout),'layout');ui.suppressClick=true;setTimeout(()=>ui.suppressClick=false,0);render();}
}
document.addEventListener('pointerup',()=>finishDrag());
document.addEventListener('pointercancel',()=>finishDrag(true));
document.addEventListener('wheel',event=>{
  if(ui.busy||!event.target.closest('.canvas-wrap'))return;
  event.preventDefault();const vp=active().layout.viewport,zoom=Math.min(1.6,Math.max(.25,vp.zoom+(event.deltaY<0?.05:-.05)));
  mutate(l=>l.viewport.zoom=zoom,'layout');
},{passive:false});
document.addEventListener('dragstart',event=>{const el=event.target.closest('[draggable]');if(el)event.dataTransfer.setData('text/studio-node',el.dataset.type);});
document.addEventListener('dragover',event=>{if(event.target.closest('.canvas-wrap'))event.preventDefault();});
document.addEventListener('drop',event=>{
  const wrap=event.target.closest('.canvas-wrap');if(!wrap||ui.busy)return;
  event.preventDefault();const type=event.dataTransfer.getData('text/studio-node');if(!Object.hasOwn(labels,type))return;
  const rect=wrap.getBoundingClientRect(),vp=active().layout.viewport;add(type,{x:Math.max(0,(event.clientX-rect.x-vp.x)/vp.zoom),y:Math.max(0,(event.clientY-rect.y-vp.y)/vp.zoom)});
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape'){ui.modal=null;ui.connect=null;ui.connecting=false;render();}
  if((event.metaKey||event.ctrlKey)&&event.key==='z'&&!event.target.closest('input,textarea,select')&&active()&&!ui.busy){event.preventDefault();store.undo(event.shiftKey);render();}
});
window.addEventListener('beforeunload',event=>{if(store.unsaved()){event.preventDefault();event.returnValue='';}});
await store.boot();
if(s.phase==='ready'&&query.has('app')) {
  const requestedView=ui.view,source=ui.source,runId=query.get('run');
  await openApp(query.get('app'));
  if(s.phase==='ready'){
    ui.view=['editor','use','runs','versions','tools','apps'].includes(requestedView)?requestedView:'editor';render();
    if(ui.view==='use')await loadSource(source);
    if(runId&&['use','runs'].includes(ui.view))await loadRun(runId);
    syncURL();
  }
}
ui.busy=false;render();
