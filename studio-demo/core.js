/* Browser-local workflow definitions, validation and deterministic execution. */
(function (root) {
  'use strict';
  const T = typeof module !== 'undefined' && module.exports ? require('./tool-catalog.js') : root.HarnessTools;
  const clone = value => JSON.parse(JSON.stringify(value));
  const uid = prefix => `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  const field = (key, label, type, defaultValue) => ({key, label, type, required: true, defaultValue});
  const DEFAULT_FIELDS = [field('topic', '学习主题', 'text', '分数加减法'), field('level', '当前基础', 'text', '会算简单分数，但通分容易出错'), field('duration', '可用时间（分钟）', 'number', 15)];
  const ROLE_DEFAULTS = [
    {id: 'analyst', name: '需求分析员', model: 'DeepSeek · 模拟', prompt: '根据用户的学习主题、基础和可用时间，提取学习目标与薄弱点。只使用本节点明确提供的信息。'},
    {id: 'planner', name: '学习规划师', model: 'DeepSeek · 模拟', prompt: '设计适合用户基础的学习方案，包含讲解、练习、回顾。各部分标注明确的整数分钟。收到修订意见时保留原始约束，只修改必要内容。'},
    {id: 'reviewer', name: '独立审核员', model: 'Gemini · 模拟', prompt: '独立检查当前精确候选是否满足用户要求。返回 verdict（pass / revise / reject）和 feedback。审核意见不能替代程序计算。'}
  ];
  const meta = {
    start: {name: '开始', icon: 'play', color: 'teal', description: '定义应用输入'},
    tool: {name: '工具', icon: 'wrench', color: 'violet', description: '由连线固定触发调用'},
    agent: {name: 'Agent', icon: 'sparkles', color: 'blue', description: '调用可复用角色'},
    condition: {name: '条件分支', icon: 'branch', color: 'amber', description: '根据结果选择路径'},
    end: {name: '结束', icon: 'flag', color: 'gray', description: '返回结果或结束任务'}
  };
  function template(blank = false) {
    const nodes = blank ? [
      {id: 'start', type: 'start', name: '用户输入', x: 100, y: 170, fields: [field('message', '任务要求', 'text', '请帮我安排学习计划')]},
      {id: 'end', type: 'end', name: '返回结果', x: 430, y: 170, outcome: 'success', resultRef: 'input.message'}
    ] : [
      {id: 'start', type: 'start', name: '用户输入', x: 40, y: 45, fields: clone(DEFAULT_FIELDS)},
      {id: 'analysis', type: 'agent', name: '分析学习需求', x: 290, y: 45, roleId: 'analyst', behavior: 'analyze', task: '明确学习目标和薄弱点。', mappings: [{key: 'topic', ref: 'input.topic'}, {key: 'level', ref: 'input.level'}, {key: 'duration', ref: 'input.duration'}]},
      {id: 'generate', type: 'agent', name: '生成学习方案', x: 540, y: 45, roleId: 'planner', behavior: 'generate', task: '根据需求分析，生成有明确时长的方案。', mappings: [{key: 'analysis', ref: 'analysis'}, {key: 'topic', ref: 'input.topic'}, {key: 'duration', ref: 'input.duration'}]},
      {id: 'review', type: 'agent', name: '检查与独立审核', x: 540, y: 255, roleId: 'reviewer', behavior: 'review', task: '先检查时间合计，再独立审核当前候选。', checkTime: true, mappings: [{key: 'candidate', ref: 'workflow.candidate'}, {key: 'duration', ref: 'input.duration'}, {key: 'requirements', ref: 'input'}]},
      {id: 'decision', type: 'condition', name: '是否满足交付要求', x: 290, y: 255, valueRef: 'review.verdict', expected: 'pass'},
      {id: 'success', type: 'end', name: '交付学习方案', x: 40, y: 255, outcome: 'success', resultRef: 'workflow.candidate'},
      {id: 'revise', type: 'agent', name: '根据意见修订', x: 290, y: 465, roleId: 'planner', behavior: 'revise', task: '根据审核反馈修订，保留用户的时间限制。', mappings: [{key: 'candidate', ref: 'workflow.candidate'}, {key: 'feedback', ref: 'review.feedback'}, {key: 'topic', ref: 'input.topic'}, {key: 'duration', ref: 'input.duration'}]},
      {id: 'failure', type: 'end', name: '说明未完成原因', x: 40, y: 465, outcome: 'failure', resultRef: 'review.feedback'}
    ];
    const links = blank ? [['start', 'end', 'next']] : [
      ['start', 'analysis', 'next'], ['analysis', 'generate', 'next'], ['generate', 'review', 'next'], ['review', 'decision', 'next'],
      ['decision', 'success', 'pass'], ['decision', 'revise', 'revise'], ['decision', 'failure', 'reject'], ['revise', 'review', 'feedback']
    ];
    for (const node of nodes) if (node.type === 'agent') node.useTools = true;
    return {toolSchemaVersion:1, toolBindings:T.bindings(), nodes, edges: links.map(([source, target, branch], i) => ({id: `edge_${i}`, source, target, branch})), roles: ROLE_DEFAULTS.map(role=>({...clone(role),allowedTools:role.id==='planner'?['question_bank','sum_minutes']:[]})), settings: {maxCalls: 8, maxToolCalls:8, maxRevisions: 1, timeout: 60, requireApproval: !blank}};
  }
  function createApp(name = '15 分钟学习方案助手', blank = false, kind = 'learning') {
    return {id: uid('app'), name, description: blank ? '从空白画布开始，组织你的 Agent 团队。' : '从学习目标到可执行计划，让每一次交付都经过检查。', createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(), draft: kind === 'tools' ? toolTemplate() : template(blank), versions: [], currentVersionId: null, runs: []};
  }
  function toolTemplate() {
    const config=template();
    config.settings.requireApproval=false;
    config.nodes=[
      {id:'start',type:'start',name:'用户输入',x:40,y:100,fields:clone(DEFAULT_FIELDS)},
      {id:'bank',type:'tool',name:'查询示例题库',x:300,y:100,toolId:'question_bank',arguments:T.defaultArguments('question_bank',['input.topic'])},
      {id:'generate',type:'agent',name:'参考题库生成方案',x:560,y:100,roleId:'planner',behavior:'generate',useTools:true,task:'使用显式题库节点的结果安排练习，并计算总时长。',mappings:[{key:'topic',ref:'input.topic'},{key:'duration',ref:'input.duration'},{key:'questionBank',ref:'bank'}]},
      {id:'success',type:'end',name:'返回示例方案',x:560,y:350,outcome:'success',resultRef:'generate'}
    ];
    config.edges=[{id:'tools_e1',source:'start',target:'bank',branch:'next'},{id:'tools_e2',source:'bank',target:'generate',branch:'next'},{id:'tools_e3',source:'generate',target:'success',branch:'next'}];
    return config;
  }
  // Explicit migration of the original no-tools configuration format.
  function normalizeConfig(value) {
    const config=clone(value);
    if(config.toolSchemaVersion===undefined){
      config.toolSchemaVersion=1;config.toolBindings=T.bindings();config.settings.maxToolCalls=8;
      config.roles=config.roles.map(role=>({...role,allowedTools:[]}));
      config.nodes=config.nodes.map(node=>node.type==='agent'?{...node,useTools:false}:node);
    }
    return config;
  }
  function outputs(node) {
    if (node.type === 'tool') return T.catalog.find(tool=>tool.id===node.toolId)?.outputFields || [];
    if (node.type === 'start') return (node.fields || []).map(f => f.key);
    if (node.type === 'condition') return ['branch', 'value'];
    if (node.type === 'end') return ['result'];
    return {analyze: ['goal', 'focus', 'duration'], generate: ['topic', 'sections', 'total'], revise: ['topic', 'sections', 'total'], review: ['verdict', 'feedback', 'checks', 'candidate'], custom: ['text']}[node.behavior] || ['text'];
  }
  function references(config) {
    const start = config.nodes.find(n => n.type === 'start');
    const refs = [{ref: 'input', label: '开始 · 全部输入'}, {ref: 'workflow.candidate', label: '流程 · 最新候选方案'}];
    refs.push({ref:'workflow.candidate.sections.*.minutes',label:'最新候选 · 各环节分钟数'});
    for (const f of start?.fields || []) refs.push({ref: `input.${f.key}`, label: `开始 · ${f.label}`});
    for (const node of config.nodes.filter(n => n.type !== 'start' && n.type !== 'end')) {
      refs.push({ref: node.id, label: `${node.name} · 全部输出`});
      if(node.type==='tool'&&!T.catalog.some(tool=>tool.id===node.toolId))continue;
      if(node.type==='agent'&&['generate','revise'].includes(node.behavior))refs.push({ref:`${node.id}.sections.*.minutes`,label:`${node.name} · 各环节分钟数`});
      for (const key of outputs(node)) refs.push({ref: `${node.id}.${key}`, label: `${node.name} · ${key}`});
    }
    return refs;
  }
  function validate(rawConfig) {
    const issues = [];
    const add = (nodeId, message) => issues.push({nodeId, message});
    if (!rawConfig || !Array.isArray(rawConfig.nodes) || !Array.isArray(rawConfig.edges) || !Array.isArray(rawConfig.roles) || !rawConfig.settings) return [{nodeId: null, message: '流程配置结构不完整。'}];
    const config=normalizeConfig(rawConfig);
    if(config.toolSchemaVersion!==1||!Array.isArray(config.toolBindings))return [{nodeId:null,message:'不支持的工具配置版本。'}];
    const nodes = config.nodes, edges = config.edges, ids = new Set(nodes.map(n => n.id));
    if (ids.size !== nodes.length) add(null, '节点 ID 必须唯一。');
    if (new Set(edges.map(e => e.id)).size !== edges.length) add(null, '连线 ID 必须唯一。');
    if (new Set(config.roles.map(r => r.id)).size !== config.roles.length) add(null, '角色 ID 必须唯一。');
    const starts = nodes.filter(n => n.type === 'start');
    if (starts.length !== 1) add(null, '流程必须包含且只包含一个开始节点。');
    if (!nodes.some(n => n.type === 'end')) add(null, '请添加至少一个结束节点。');
    const refs = new Set(references(config).map(r => r.ref));
    const toolIds=new Set(T.catalog.map(tool=>tool.id));
    if(new Set(config.toolBindings.map(b=>b.toolId)).size!==config.toolBindings.length)add(null,'工具绑定不能重复。');
    for(const binding of config.toolBindings)if(!toolIds.has(binding.toolId)||binding.version!==T.definition(binding.toolId).version||typeof binding.enabled!=='boolean')add(null,'工具绑定不存在或版本不匹配。');
    for(const role of config.roles){
      if(!Array.isArray(role.allowedTools)||new Set(role.allowedTools).size!==role.allowedTools.length||role.allowedTools.some(id=>!toolIds.has(id)))add(null,`角色「${role.name}」的工具授权无效。`);
    }

    for (const node of nodes) {
      if (!meta[node.type]) { add(node.id, '不支持的节点类型。'); continue; }
      if (!node.name?.trim()) add(node.id, '请填写节点名称。');
      const outgoing = edges.filter(e => e.source === node.id);
      if (node.type === 'end' && outgoing.length) add(node.id, '结束节点不能有后续连线。');
      if (node.type !== 'condition' && node.type !== 'end' && outgoing.length !== 1) add(node.id, '请配置且只配置一条后续连线。');
      if (node.type === 'condition') {
        for (const branch of ['pass', 'revise', 'reject']) if (outgoing.filter(e => e.branch === branch).length !== 1) add(node.id, `请配置一条「${branchLabel(branch)}」分支。`);
        if (outgoing.length !== 3) add(node.id, '条件节点需要通过、修改和终止三条分支。');
        if (!refs.has(node.valueRef)) add(node.id, '条件引用不存在，请重新选择判断字段。');
      }
      if (node.type === 'start') {
        if (!node.fields?.length) add(node.id, '请定义至少一个输入字段。');
        const keys = new Set();
        for (const f of node.fields || []) {
          if (!/^[a-z][a-z0-9_]*$/.test(f.key) || keys.has(f.key)) add(node.id, '输入字段标识应为唯一的英文小写字母、数字或下划线。');
          if (!f.label?.trim() || !['text', 'number'].includes(f.type)) add(node.id, '请填写有效的输入名称与类型。');
          keys.add(f.key);
        }
      }
      if(node.type==='tool'){
        const def=T.catalog.find(tool=>tool.id===node.toolId), binding=config.toolBindings.find(b=>b.toolId===node.toolId);
        if(!def||!binding?.enabled)add(node.id,'请选择已启用的工具。');
        else {
          const args=node.arguments;
          if(!Array.isArray(args))add(node.id,'请配置工具参数。');
          else {
            if(new Set(args.map(a=>a.key)).size!==args.length)add(node.id,'工具参数不能重复。');
            for(const param of def.parameters)if(!args.some(a=>a.key===param.key))add(node.id,`工具缺少参数「${param.key}」。`);
            for(const arg of args){
              const param=def.parameters.find(p=>p.key===arg.key);
              if(!param){add(node.id,`工具不接受参数「${arg.key}」。`);continue;}
              if(arg.source==='reference'){if(arg.ref===node.id||arg.ref?.startsWith(node.id+'.'))add(node.id,'工具节点不能引用自己的输出。');if(!refs.has(arg.ref))add(node.id,`工具参数「${arg.key}」引用不存在。`);}
              else if(arg.source==='literal'){try{T.parseLiteral(param,arg.literal);}catch(error){add(node.id,error.message);}}
              else add(node.id,'工具参数必须使用明确引用或固定值。');
            }
          }
        }
      }
      if (node.type === 'agent') {
        const role = config.roles.find(r => r.id === node.roleId);
        if (!role) add(node.id, '请选择一个存在的角色。');
        else if (!role.prompt?.trim() || !role.model?.trim()) add(node.id, '角色缺少提示词或模拟模型档案。');
        if(typeof node.useTools!=='boolean')add(node.id,'请明确是否启用 Agent 内部工具调用。');
        if (!node.task?.trim()) add(node.id, '请填写本步骤的任务要求。');
        if (!['analyze','generate','review','revise','custom'].includes(node.behavior)) add(node.id, '请选择支持的本地模拟行为。');
        const mappings = node.mappings || [];
        if (new Set(mappings.map(m => m.key)).size !== mappings.length) add(node.id, '输入名称不能重复。');
        for (const mapping of mappings) {
          if (!mapping.key?.trim() || !refs.has(mapping.ref)) add(node.id, `输入「${mapping.key || '未命名'}」的数据来源不存在。`);
          if (mapping.ref === node.id || mapping.ref?.startsWith(`${node.id}.`)) add(node.id, '节点不能引用自己的尚未生成的输出。');
        }
        const required = {analyze: ['topic','level','duration'], generate: ['topic','duration'], review: ['candidate','duration'], revise: ['candidate','feedback','topic','duration'], custom: []}[node.behavior] || [];
        for (const key of required) if (!mappings.some(m => m.key === key && m.ref)) add(node.id, `模拟行为需要「${key}」输入，请添加映射。`);
      }
      if (node.type === 'end' && (!['success','failure'].includes(node.outcome) || !refs.has(node.resultRef))) add(node.id, '请选择有效的结束方式和返回数据。');
    }
    for (const edge of edges) {
      const source = nodes.find(n => n.id === edge.source), target = nodes.find(n => n.id === edge.target);
      if (!source || !target) { add(null, '连线引用了不存在的节点。'); continue; }
      if (source.id === target.id || target.type === 'start') add(source.id, '不允许连接自己或回到开始节点。');
      if (edge.branch === 'feedback' && !(source.type === 'agent' && source.behavior === 'revise' && target.type === 'agent' && target.behavior === 'review')) add(source.id, '有限修订连接只能从修订节点回到审核节点。');
      if (source.type !== 'condition' && !['next','feedback'].includes(edge.branch)) add(source.id, '普通节点请选择顺序或有限修订连线。');
    }
    const plainEdges = edges.filter(e => e.branch !== 'feedback' && ids.has(e.source) && ids.has(e.target));
    const visited = new Set(), stack = new Set();
    function visit(id) {
      if (stack.has(id)) { add(id, '发现普通循环，请改用有限修订连接。'); return; }
      if (visited.has(id)) return;
      visited.add(id); stack.add(id);
      for (const e of plainEdges.filter(e => e.source === id)) visit(e.target);
      stack.delete(id);
    }
    for (const n of nodes) visit(n.id);
    if (starts.length === 1) {
      const reachable = new Set();
      function reach(id) { if (reachable.has(id)) return; reachable.add(id); for (const e of edges.filter(e => e.source === id)) reach(e.target); }
      reach(starts[0].id);
      for (const n of nodes) if (!reachable.has(n.id)) add(n.id, '节点未连接到开始节点。');
    }
    // Data must exist before use on every incoming path. Bounded feedback paths
    // preserve the first pass outputs, so dominance uses the acyclic graph.
    const ancestors = new Map();
    function dominates(target, source, seen = new Set()) {
      if (target === source) return true;
      if (seen.has(target)) return false;
      const incoming = plainEdges.filter(e => e.target === target);
      if (!incoming.length) return false;
      const nextSeen = new Set([...seen, target]);
      return incoming.every(e => dominates(e.source, source, nextSeen));
    }
    if (!issues.some(i => i.message.includes('循环'))) for (const n of nodes) {
      const used = n.type === 'tool' ? (n.arguments||[]).filter(a=>a.source==='reference').map(a=>a.ref) : n.type === 'agent' ? (n.mappings || []).map(m => m.ref) : n.type === 'condition' ? [n.valueRef] : n.type === 'end' ? [n.resultRef] : [];
      for (const ref of used) {
        const source = ref?.split('.')[0];
        if (ids.has(source) && source !== n.id && !dominates(n.id, source)) add(n.id, `数据「${ref}」不是所有路径上都已执行的前序输出。`);
      }
    }
    for (const [key, min, max] of [['maxToolCalls',0,32], ['maxCalls',1,32], ['maxRevisions',0,3], ['timeout',1,300]]) if (!Number.isInteger(config.settings[key]) || config.settings[key] < min || config.settings[key] > max) add(null, '运行限制应为有效范围内的整数。');
    return issues;
  }
  function branchLabel(branch) { return {next:'顺序执行',pass:'通过',revise:'需要修改',reject:'拒绝 / 耗尽',feedback:'有限修订'}[branch] || branch; }
  function lookup(run, ref) {
    const [head,...parts]=ref.split('.');
    const initial=head==='input'?run.inputs:head==='workflow'?run.workflow:run.values[head];
    function walk(value,path){
      if(value===undefined)throw new Error(`输入数据尚不可用：${ref}`);
      if(!path.length)return value;
      const [key,...rest]=path;
      if(key==='*'){if(!Array.isArray(value))throw new Error('字段投影需要数组。');return value.map(item=>walk(item,rest));}
      return walk(value?.[key],rest);
    }
    return clone(walk(initial,parts));
  }
  function invokeTool(run,node,record,toolId,args,owner) {
    const call={id:uid('tool'),nodeId:node.id,executionId:record.id,roleId:owner==='agent'?node.roleId:null,owner,toolId,version:null,arguments:clone(args),status:'running',charged:false,startedAt:new Date().toISOString(),output:null,error:null,mode:'local_mock'};
    run.toolCalls.push(call);record.toolCallIds.push(call.id);
    try{
      if(run.toolCallCount>=run.config.settings.maxToolCalls)throw new T.ToolFailure('budget_exceeded','工具调用预算已耗尽。');
      run.toolCallCount++;call.charged=true;
      const definition=T.definition(toolId);call.version=definition.version;
      const binding=run.config.toolBindings.find(b=>b.toolId===toolId);
      if(!binding?.enabled)throw new T.ToolFailure('permission_denied','工具未在当前应用中启用。');
      if(binding.version!==definition.version)throw new T.ToolFailure('version_mismatch','工具版本与运行快照不一致。');
      if(owner==='agent'){
        const role=run.config.roles.find(r=>r.id===node.roleId);
        if(!node.useTools||!role.allowedTools.includes(toolId))throw new T.ToolFailure('permission_denied','当前角色无权调用该工具。');
      }
      T.validate(definition.inputSchema,args);
      if(run.scenario==='tool_failure')throw new T.ToolFailure('execution_failed','受控示例：本地工具执行失败。');
      if(run.scenario==='tool_timeout')throw new T.ToolFailure('timeout','受控示例：工具超时，未自动重试。');
      call.output=T.execute(toolId,args);call.status='completed';return clone(call.output);
    }catch(error){call.status='failed';call.error={code:error.code||'execution_failed',message:error.message};throw error;}
    finally{call.finishedAt=new Date().toISOString();}
  }
  function visibleTools(run,node){
    if(!node.useTools)return [];
    const role=run.config.roles.find(r=>r.id===node.roleId);
    return role.allowedTools.filter(id=>run.config.toolBindings.some(b=>b.toolId===id&&b.enabled));
  }
  function makeRun(config, inputs, scenario = 'revise', version = '草稿预览', versionId = null) {
    config=normalizeConfig(config);
    const issues = validate(config);
    if (issues.length) throw new Error(issues[0].message);
    const start = config.nodes.find(n => n.type === 'start');
    const cleanInputs = {};
    for (const f of start.fields) {
      let value = inputs[f.key];
      if (!f.required && (value === '' || value === undefined || value === null)) { cleanInputs[f.key] = null; continue; }
      if (f.required && (value === '' || value === undefined || value === null || typeof value === 'string' && !value.trim())) throw new Error(`请填写「${f.label}」。`);
      if (f.type === 'number') { value = Number(value); if (!Number.isFinite(value) || value <= 0 || !Number.isInteger(value)) throw new Error(`「${f.label}」需要填写正整数。`); }
      cleanInputs[f.key] = value ?? '';
    }
    return {id: uid('run'), config: clone(config), inputs: cleanInputs, scenario, version, versionId, status: 'running', createdAt: new Date().toISOString(), startedMs: Date.now(), finishedAt: null, cursor: start.id, values: {}, workflow: {candidate: null, review: null}, records: [], revisions: 0, modelSteps: 0, toolCalls:[], toolCallCount:0, apiCalls: 0, tokenUsage: null, result: null, error: null};
  }
  function createPlan(topic, duration, overshoot) {
    const total = Number(duration) + overshoot;
    if (!Number.isInteger(total) || total <= 0) throw new Error('时间输入必须为正整数。');
    const lecture = Math.floor(total / 3), recap = Math.floor(total * 2 / 15), practice = total - lecture - recap;
    return {topic, sections: [{name:'讲解',minutes:lecture,content:`围绕「${topic}」梳理关键方法，观察一个示例。`},{name:'练习',minutes:practice,content:'先做基础练习，再核对步骤，重点关注容易出错的位置。'},{name:'回顾',minutes:recap,content:'回顾本次错误，记录下一次需要复习的内容。'}], total};
  }
  function stop(run, status, error = null) { run.status = status; run.error = error; run.finishedAt = new Date().toISOString(); return run; }
  function step(run) {
    if (run.status !== 'running') return run;
    const node = run.config.nodes.find(n => n.id === run.cursor);
    const record = {id: uid('step'), nodeId: run.cursor, name: node?.name || '未知节点', type: node?.type, behavior: node?.behavior, status:'running', startedAt:new Date().toISOString(), input:null, output:null, toolCallIds:[]};
    run.records.push(record);
    try {
      if (!node) throw new Error('执行节点不存在。');
      if (Date.now() - run.startedMs >= run.config.settings.timeout * 1000) throw new Error('任务已超过配置的执行期限。');
      let result, branch = 'next';
      if (node.type === 'start') { record.input = clone(run.inputs); result = clone(run.inputs); }
      if(node.type==='tool'){
        const definition=T.definition(node.toolId);
        const args=Object.fromEntries(node.arguments.map(arg=>[arg.key,arg.source==='reference'?lookup(run,arg.ref):T.parseLiteral(definition.parameters.find(p=>p.key===arg.key),arg.literal)]));
        record.input=clone(args);result=invokeTool(run,node,record,node.toolId,args,'node');
      }
      if (node.type === 'agent') {
        if (run.modelSteps >= run.config.settings.maxCalls) throw new Error('模拟模型步骤预算已耗尽。');
        if (node.behavior === 'revise') {
          if (run.revisions >= run.config.settings.maxRevisions) throw new Error('允许的修订次数已耗尽。');
          run.revisions++;
        }
        run.modelSteps++;
        const input = Object.fromEntries((node.mappings || []).map(m => [m.key, lookup(run,m.ref)]));
        const role = run.config.roles.find(r => r.id === node.roleId);
        record.input = {...input, role: role.name, model: role.model, prompt: role.prompt, task: node.task, toolsVisible:visibleTools(run,node)};
        const allowed=visibleTools(run,node);
        if (run.scenario === 'timeout' && node.behavior === 'generate') throw new Error('受控超时示例：模拟模型未在期限内返回。');
        if (node.behavior === 'analyze') result = {goal:`在 ${input.duration} 分钟内练习${input.topic}`, focus:input.level, duration:input.duration};
        else if (node.behavior === 'generate' || node.behavior === 'revise') {
          const overshoot = node.behavior === 'generate' ? run.scenario === 'pass' || !run.config.settings.requireApproval ? 0 : 3 : run.scenario === 'fail' ? 2 : 0;
          let bank=input.questionBank;
          if(node.behavior==='generate'&&!bank&&allowed.includes('question_bank'))bank=invokeTool(run,node,record,'question_bank',{topic:input.topic,limit:3},'agent');
          result = createPlan(input.topic, input.duration, overshoot);
          if(bank?.questions?.length)result.sections[1].content=`使用本地示例题库的 ${bank.questions.length} 道练习，例如 ${bank.questions[0].prompt}；题目与参考答案见工具记录。`;
          if(node.behavior==='revise')result.sections[1].content=input.candidate.sections[1].content;
          if(allowed.includes('sum_minutes'))result.total=invokeTool(run,node,record,'sum_minutes',{minutes:result.sections.map(s=>s.minutes)},'agent').total;
          run.workflow.candidate = clone(result);
        } else if (node.behavior === 'review') {
          const candidate = input.candidate;
          if (!candidate || !Array.isArray(candidate.sections) || !candidate.sections.every(s => Number.isInteger(s.minutes) && s.minutes >= 0)) throw new Error('待审核候选缺少有效的分段时长。');
          const total = allowed.includes('sum_minutes')?invokeTool(run,node,record,'sum_minutes',{minutes:candidate.sections.map(s=>s.minutes)},'agent').total:candidate.sections.reduce((sum,s)=>sum+s.minutes,0);
          const passed = !node.checkTime || total <= Number(input.duration);
          result = {verdict:passed?'pass':'revise',feedback:passed?'时间约束满足；模拟独立审核批准当前精确候选。':`当前合计 ${total} 分钟，超过 ${input.duration} 分钟上限。请保留任务要求并缩短安排。`,checks:{time:node.checkTime?{total,limit:Number(input.duration),passed}:'未启用'},candidate:clone(candidate), independentReview:passed?'模拟批准':'未执行：程序检查已阻断'};
          run.workflow.review = clone(result);
        } else {
          const vars = {input:run.inputs,...input};
          const text = `${role.prompt}\n\n${node.task}`.replace(/\{\{\s*([\w.]+)\s*\}\}/g,(_,path)=>{let v=vars; for(const k of path.split('.')) v=v?.[k]; return v===undefined?`[未绑定：${path}]`:typeof v==='object'?JSON.stringify(v):String(v);});
          const toolResults={};
          if(allowed.includes('text_stats'))toolResults.text_stats=invokeTool(run,node,record,'text_stats',{text},'agent');
          result = {text:`【本地模板模拟】\n${text}`, inputs:input,toolResults};
        }
      }
      if (node.type === 'condition') {
        const value = lookup(run,node.valueRef);
        record.input = {value,expected:node.expected,revisions:run.revisions,limit:run.config.settings.maxRevisions};
        branch = String(value) === String(node.expected) ? 'pass' : value === 'reject' || run.revisions >= run.config.settings.maxRevisions ? 'reject' : 'revise';
        result = {value,branch};
      }
      if (node.type === 'end') {
        result = lookup(run,node.resultRef); record.input = clone(result);
        if (node.outcome === 'failure') { record.output = result; record.status='completed'; record.finishedAt=new Date().toISOString(); run.result=null; return stop(run,'failed',typeof result==='string'?result:'流程进入未完成出口。'); }
        if (run.config.settings.requireApproval && (run.workflow.review?.verdict !== 'pass' || JSON.stringify(run.workflow.review.candidate) !== JSON.stringify(run.workflow.candidate) || JSON.stringify(result) !== JSON.stringify(run.workflow.review.candidate))) throw new Error('当前精确候选未经批准，不能作为最终回复交付。');
        run.result = clone(result); record.output=clone(result); record.status='completed'; record.finishedAt=new Date().toISOString(); return stop(run,'completed');
      }
      run.values[node.id]=clone(result); record.output=clone(result); record.status='completed'; record.finishedAt=new Date().toISOString();
      const outgoing=run.config.edges.filter(e=>e.source===node.id);
      const edge=node.type==='condition'?outgoing.find(e=>e.branch===branch):outgoing[0];
      if (!edge) throw new Error('当前路径缺少后续节点。');
      record.edgeId=edge.id; run.cursor=edge.target;
      if (run.records.length > 150) throw new Error('执行步骤达到演示上限，任务停止。');
    } catch(error) { record.status='failed'; record.error=error.message; record.finishedAt=new Date().toISOString(); stop(run,'failed',error.message); }
    return run;
  }
  function version(app, notes='') {
    app.draft=normalizeConfig(app.draft);
    const issues=validate(app.draft);
    if(issues.length) throw new Error(issues[0].message);
    const result={id:uid('version'),name:`v${app.versions.length+1}`,createdAt:new Date().toISOString(),notes,config:clone(app.draft)};
    app.versions.push(result); app.currentVersionId=result.id; return result;
  }
  function hydrate(state) {
    if (!state || state.schemaVersion!==1 || !Array.isArray(state.apps) || !state.apps.length) throw new Error('保存的数据格式不受支持。');
    for(const app of state.apps) {
      if(!app.id || !app.draft || !Array.isArray(app.versions) || !Array.isArray(app.runs)) throw new Error('应用数据不完整。');
      if(!Array.isArray(app.draft.nodes) || !Array.isArray(app.draft.edges) || !Array.isArray(app.draft.roles) || !app.draft.settings) throw new Error('应用草稿格式不完整。');
      app.draft=normalizeConfig(app.draft);
      for(const v of app.versions){v.config=normalizeConfig(v.config);if(validate(v.config).length)throw new Error('应用版本包含无效配置。');}
      for(const run of app.runs)if(run.toolCalls===undefined){run.config=normalizeConfig(run.config);run.toolCalls=[];run.toolCallCount=0;for(const record of run.records)record.toolCallIds=[];}
      for(const run of app.runs) if(run.status==='running') stop(run,'interrupted','页面已关闭或刷新，本次本地模拟已中断。请主动重新运行。');
    }
    return state;
  }
  const api={clone,uid,meta,template,toolTemplate,normalizeConfig,tools:T,invokeTool,lookup,createApp,outputs,references,validate,branchLabel,makeRun,step,stop,version,hydrate};
  root.HarnessDemo=api;
  if(typeof module!=='undefined' && module.exports) module.exports=api;
})(typeof globalThis!=='undefined'?globalThis:window);
