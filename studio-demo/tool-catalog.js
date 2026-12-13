/* Local tool implementations. No network, database access or arbitrary code. */
(function (root) {
  'use strict';
  const copy = value => JSON.parse(JSON.stringify(value));
  class ToolFailure extends Error {
    constructor(code, message) { super(message); this.code = code; }
  }
  const catalog = [
    {
      id: 'question_bank', version: '1', name: '查询示例题库', icon: 'book',
      description: '读取本地固定的分数练习样例，不访问网络或 PostgreSQL。',
      parameters: [
        {key:'topic',label:'学习主题',type:'string',defaultRef:'input.topic',example:'分数加减法'},
        {key:'limit',label:'题目数量',type:'integer',example:3,min:1,max:5}
      ],
      outputFields:['topic','source','questions'],
      inputSchema:{type:'object',additionalProperties:false,properties:{topic:{type:'string',minLength:1},limit:{type:'integer',minimum:1,maximum:5}},required:['topic','limit']},
      outputSchema:{type:'object',additionalProperties:false,properties:{topic:{type:'string'},source:{type:'string'},questions:{type:'array',items:{type:'object',additionalProperties:false,properties:{id:{type:'string'},prompt:{type:'string'},answer:{type:'string'}},required:['id','prompt','answer']}}},required:['topic','source','questions']},
      handler(args) {
        const questions=[{id:'fraction_01',prompt:'1/2 + 1/3 = ?',answer:'5/6'},{id:'fraction_02',prompt:'3/4 - 1/8 = ?',answer:'5/8'},{id:'fraction_03',prompt:'2/3 + 1/6 = ?',answer:'5/6'},{id:'fraction_04',prompt:'5/6 - 1/3 = ?',answer:'1/2'},{id:'fraction_05',prompt:'1/4 + 1/2 = ?',answer:'3/4'}];
        return {topic:args.topic,source:'本地固定分数题库 · 模拟数据',questions:args.topic.includes('分数')?questions.slice(0,args.limit):[]};
      }
    },
    {
      id:'sum_minutes',version:'1',name:'计算总时长',icon:'clock',
      description:'执行本地求和，返回分段时长的实际合计。',
      parameters:[{key:'minutes',label:'各环节分钟数',type:'array',example:[5,8,2],itemType:'integer',min:0,max:300,maxItems:32}],
      outputFields:['total','count'],
      inputSchema:{type:'object',additionalProperties:false,properties:{minutes:{type:'array',minItems:1,maxItems:32,items:{type:'integer',minimum:0,maximum:300}}},required:['minutes']},
      outputSchema:{type:'object',additionalProperties:false,properties:{total:{type:'integer',minimum:0},count:{type:'integer',minimum:1}},required:['total','count']},
      handler(args) { return {total:args.minutes.reduce((a,b)=>a+b,0),count:args.minutes.length}; }
    },
    {
      id:'text_stats',version:'1',name:'统计文本长度',icon:'terminal',
      description:'统计本地文本字符数与非空行数，不调用语言模型。',
      parameters:[{key:'text',label:'待统计文本',type:'string',example:'今天练习分数加减法。'}],
      outputFields:['characters','lines'],
      inputSchema:{type:'object',additionalProperties:false,properties:{text:{type:'string',minLength:1}},required:['text']},
      outputSchema:{type:'object',additionalProperties:false,properties:{characters:{type:'integer',minimum:0},lines:{type:'integer',minimum:0}},required:['characters','lines']},
      handler(args) { return {characters:Array.from(args.text).length,lines:args.text.split('\n').filter(line=>line.trim()).length}; }
    }
  ];
  function get(id) { const tool=catalog.find(tool=>tool.id===id); if(!tool)throw new ToolFailure('tool_not_found','工具未在本地目录中注册。');return tool; }
  function validate(schema,value,path='参数') {
    const fail=message=>{throw new ToolFailure('invalid_arguments',`${path}${message}`);};
    if(schema.type==='object'){
      if(value===null||typeof value!=='object'||Array.isArray(value))fail('必须为对象。');
      for(const key of schema.required||[])if(!Object.prototype.hasOwnProperty.call(value,key))fail(`缺少 ${key}。`);
      for(const [key,item] of Object.entries(value)){
        if(!schema.properties[key]){if(schema.additionalProperties===false)fail(`包含未声明字段 ${key}。`);continue;}
        validate(schema.properties[key],item,`${path}.${key}`);
      }
    }else if(schema.type==='array'){
      if(!Array.isArray(value))fail('必须为数组。');
      if(value.length<(schema.minItems||0)||value.length>(schema.maxItems??Infinity))fail('的元素数量超出范围。');
      value.forEach((item,i)=>validate(schema.items,item,`${path}[${i}]`));
    }else if(schema.type==='string'){
      if(typeof value!=='string'||value.trim().length<(schema.minLength||0))fail('需要有效文本。');
    }else if(schema.type==='integer'){
      if(!Number.isInteger(value)||value<(schema.minimum??-Infinity)||value>(schema.maximum??Infinity))fail('需要范围内的整数。');
    }
    return value;
  }
  function definition(id){const {handler,...data}=get(id);return copy(data);}
  function bindings(){return catalog.map(tool=>({toolId:tool.id,version:tool.version,enabled:true}));}
  function defaultArguments(id,availableRefs=[]) {
    return get(id).parameters.map(param=>param.defaultRef&&availableRefs.includes(param.defaultRef)?{key:param.key,source:'reference',ref:param.defaultRef}:{key:param.key,source:'literal',literal:typeof param.example==='string'?param.example:JSON.stringify(param.example)});
  }
  function parseLiteral(param,literal){
    if(param.type==='string')return literal;
    let value;
    try{value=JSON.parse(literal);}catch{throw new ToolFailure('invalid_arguments',`「${param.label}」需要有效的 ${param.type==='array'?'JSON 数组':'整数'}。`);}
    validate(getSchema(param),value,param.label);return value;
  }
  function getSchema(param){return param.type==='array'?{type:'array',minItems:1,maxItems:param.maxItems,items:{type:param.itemType,minimum:param.min,maximum:param.max}}:param.type==='integer'?{type:'integer',minimum:param.min,maximum:param.max}:{type:'string',minLength:1};}
  function execute(id,args){const tool=get(id);validate(tool.inputSchema,args);const result=tool.handler(copy(args));try{validate(tool.outputSchema,result,'结果');}catch(error){throw new ToolFailure('invalid_result',error.message);}return copy(result);}
  const api={catalog:catalog.map(tool=>definition(tool.id)),get,definition,bindings,defaultArguments,parseLiteral,validate,execute,ToolFailure};
  root.HarnessTools=api;
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof globalThis!=='undefined'?globalThis:window);
