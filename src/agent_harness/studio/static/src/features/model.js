export const labels = {start: '开始', agent: 'Agent', tool: '工具', condition: '条件', end: '结束'};
export const nodeIcons = {start: 'play', agent: 'sparkles', tool: 'wrench', condition: 'branch', end: 'flag'};
export const emptySchema = () => ({type: 'object', additionalProperties: false, properties: {text: {type: 'string', minLength: 1}}, required: ['text']});
export const inputSchema = config => config.schemas[config.workflow.nodes.find(node => node.id === config.workflow.entry_node).input_schema_id];
export const uid = prefix => prefix + '_' + crypto.randomUUID().slice(0, 8);
// JSONB can reorder keys and Pydantic emits the optional projection as null.
// Neither changes which data a reference points to.
export function referenceKey(ref) {
  const key={source:ref.source,path:ref.path};
  if(ref.source==='node')key.node_id=ref.node_id;
  if(ref.source==='revision'){key.region_id=ref.region_id;key.slot=ref.slot;}
  if(ref.projection)key.projection={kind:ref.projection.kind,path:ref.projection.path};
  return JSON.stringify(key);
}

export function references(config, catalog) {
  const result = [];
  function visit(schema, ref, label) {
    result.push({value: JSON.stringify(ref), label});
    if (schema.type === 'object') {
      for (const [key, child] of Object.entries(schema.properties)) visit(child, {...ref, path: [...ref.path, key]}, label + ' → ' + key);
    } else if (schema.type === 'array' && schema.items.type === 'object') {
      for (const key of Object.keys(schema.items.properties)) result.push({
        value: JSON.stringify({...ref, projection: {kind: 'array_field', path: [key]}}), label: label + ' → 每项.' + key,
      });
    }
  }
  visit(inputSchema(config), {source: 'input', path: []}, '用户输入');
  for (const node of config.workflow.nodes) {
    if (node.type === 'agent' && node.operation === 'generate') visit(config.schemas[node.output_schema_id], {source: 'node', node_id: node.id, path: []}, node.name);
    if (node.type === 'tool') {
      const tool = catalog.tools.find(tool => tool.tool_id === node.tool_id);
      visit(tool.result_schema, {source: 'node', node_id: node.id, path: []}, node.name);
    }
    if (node.type === 'agent' && node.operation === 'review') visit({type:'object',properties:{verdict:{type:'string'},feedback:{type:'string'}}}, {source:'node',node_id:node.id,path:[]},node.name);
  }
  for (const region of config.workflow.revision_regions) {
    const source=config.workflow.nodes.find(node=>node.id===region.candidate_ref.node_id);
    let schema=config.schemas[source.output_schema_id];
    for(const key of region.candidate_ref.path)schema=schema.type==='array'?schema.items:schema.properties[key];
    for (const slot of ['candidate','approved_candidate']) visit(schema,{source:'revision',region_id:region.id,slot,path:[]},`${region.id} → ${slot}`);
    visit({type:'object',properties:{verdict:{type:'string'},feedback:{type:'string'}}},{source:'revision',region_id:region.id,slot:'feedback',path:[]},`${region.id} → 审核反馈`);
  }
  return result;
}

export function addNode(config, type, catalog) {
  const id = uid(type); const common = {id, type, name: labels[type] + '节点'};
  let node;
  if (type === 'agent') {
    if (!config.roles.length) config.roles.push({id: uid('role'), name: '通用助手', model_profile: 'default', prompt: '按任务与输出 Schema 生成结构化 JSON。', max_context_chars: 24000, allowed_tools: []});
    const schemaId = uid('output'); config.schemas[schemaId] = emptySchema();
    node = {...common, role_id: config.roles[0].id, operation: 'generate', task: '处理输入并生成结构化结果。', inputs: {task: {source: 'input', path: []}}, output_schema_id: schemaId, tool_mode: 'off'};
  } else if (type === 'tool') {
    const tool = catalog.tools.find(tool => tool.tool_id === 'text_stats');
    node = {...common, tool_id: tool.tool_id, arguments: {text: {source: 'literal', value: '工具示例文本'}}};
    if (!config.tool_bindings.some(binding => binding.tool_id === tool.tool_id)) config.tool_bindings.push({tool_id: tool.tool_id, version: tool.version, enabled: true});
  } else if (type === 'condition') node = {...common, value_ref: {source: 'input', path: []}, operator: 'eq', expected: true};
  else if (type === 'end') node = {...common, outcome: 'success', result_ref: {source: 'input', path: []}};
  else node = {...common, input_schema_id: config.workflow.nodes.find(node => node.type === 'start').input_schema_id};
  config.workflow.nodes.push(node); return node;
}

export function parseForm(form, schema) {
  const values = {};
  for (const [key, item] of Object.entries(schema.properties)) {
    const control = form.elements.namedItem('input:' + key);
    if (!schema.required.includes(key) && control.value === '') continue;
    if (item.type === 'boolean') values[key] = control.value === 'true';
    else if (item.type === 'integer' || item.type === 'number') values[key] = Number(control.value);
    else if (item.type === 'array' || item.type === 'object') values[key] = JSON.parse(control.value);
    else values[key] = control.value;
  }
  return values;
}
