# 第 02 步：定义加载、引用校验与编译

本阶段从 `team.json` 得到完整且不可变的 `ResolvedTeamSpec`，其中嵌入所有
`ResolvedAgentSpec`。加载、校验及编译不读取 API Key、不配置或请求模型、不创建运行 Agent。
字段契约及默认值仍以[版本 1 类型与 Schema](DEFINITION_SPECS.md)为准，没有新增定义字段。

## 最短用法

在已安装本项目的环境中：

```python
from agent_harness.conversation import DefinitionError, load_definition

try:
    team = load_definition("/path/to/definitions/team.json", model_profiles={"default"})
except DefinitionError as error:
    for issue in error.issues:
        print(issue)  # 文件、字段、分类及固定说明，不含原始输入值
else:
    print(team.id, team.content_hash)
    snapshot = team.model_dump_json()
```

`model_profiles` 由宿主提供，必填，可为档案名称集合、名称迭代器或映射的键。
传映射时只读取名称，完全不检查值、不调用客户端或 `ensure_configured()`，也不序列化值。
空集合不会自动获得 `default` 档案；如果定义使用 `default`，宿主必须提供这个名称。
传入单个字符串、空白名称或非字符串名称属于调用错误，抛出 `TypeError`。

第 03 步 [Factory](CONVERSATION_AGENTS.md) 接收编译后的 AgentSpec 和独立运行服务。加载成功只证明定义包可编译，
不表示已经完成模型配置或对话初始化。本阶段没有新增 CLI 命令。

## 文件及校验规则

1. `team_path` 是具体 Team JSON 文件，不自动把目录转换成 `team.json`。
   相对入口路径按当前工作目录解析。
2. `agents_dir` 相对 Team 文件所在目录解析；仅扫描该目录顶层、名称以
   `.agent.json` 结尾的文件，按文件名稳定排序。忽略其他 JSON、Markdown、嵌套文件及目录。
   匹配后缀的符号链接会读取目标；断开的链接明确报错。
3. Agent 身份来自 JSON 的 `id`，与文件名无关。`prompt.file` 相对该 Agent 定义文件所在目录解析。
   路径支持 `..` 和绝对路径，按 `Path.resolve()` 规范化；符号链接使用目标的规范路径。
   不展开环境变量或 `~`。相对引用不以进程工作目录为基准。
4. JSON 与外部 Prompt 均按 UTF-8 读取。Prompt 保留全部正文、前后空白及 CRLF 换行，
   但纯空白文件被拒绝。文件不存在、目录代替文件、无读取权限、非法 UTF-8 或无效路径均明确报错。
5. JSON 各级对象的重复字段、坏 JSON、非有限数值（包括 `1e999` 溢出）、非法 Unicode
   及过深嵌套被拒绝。重复字段带完整字段位置；坏 JSON 带行、列。
6. `SchemaValidator` 复用 `AgentSpec` / `TeamSpec`，检查严格类型、版本、未知字段、Prompt
   互斥、策略和数值约束。相互独立的 Agent 文件读取、结构及 Prompt 错误会被汇总；
   Team 自身无效时无法定位 Agent 目录，先报告 Team 错误，不返回部分结果。
7. 所有文件结构及 Prompt 有效后，`TeamValidator` 汇总重复 ID、缺失入口、接收方不存在、
   宿主未提供模型档案等错误。重复 ID 定位所有冲突文件。
8. 合法协作图可以包含循环、自引用及不连通角色，不根据固定角色名生成规则。
   深度、调用次数、字符和时间预算是不同维度，本阶段不添加它们之间任意的大小关系。
   动态深度/调用预算执行及完整上下文大小预检在后续运行阶段实现。

## 分层接口

以下对象均可从 `agent_harness.conversation` 导入，具体实现分别在
`loader.py`、`validation.py`、`compiler.py`、`errors.py`。

```python
DefinitionLoader(schema_validator: SchemaValidator | None = None)
DefinitionLoader.load(team_path: str | Path) -> LoadedTeamDefinition

SchemaValidator.validate_agent(data: object, *, path: str | Path) -> AgentSpec
SchemaValidator.validate_team(data: object, *, path: str | Path) -> TeamSpec

TeamValidator(model_profiles: Iterable[str])
TeamValidator.validate(definition: LoadedTeamDefinition) -> None

SpecCompiler.compile(definition: LoadedTeamDefinition, *, model_profiles: Iterable[str], events: EventEmitter | None = None) -> ResolvedTeamSpec
load_definition(team_path: str | Path, *, model_profiles: Iterable[str], events: EventEmitter | None = None) -> ResolvedTeamSpec
```

`DefinitionLoader.load()` 执行文件读取、严格 JSON、结构和 Prompt 校验，尚未执行跨文件引用检查。
`SpecCompiler.compile()` 必定先调用 `TeamValidator`，不能绕过引用校验，验证成功后才构造解析后 Spec。
推荐使用 `load_definition()` 完成完整链路。
第 08 步起，成功编译通过可选 emitter 报告团队及角色 definition_loaded 元数据；
不会默认打印 Prompt 或因可选消费者异常改变定义结果，详见[事件说明](EVENTS_AND_OBSERVABILITY.md)。

加载器返回的记录为冻结的数据类：

```python
LoadedAgentDefinition(definition_json: str, prompt: str, source: DefinitionSource)
LoadedTeamDefinition(definition_json: str, agents: tuple[LoadedAgentDefinition, ...], source: DefinitionSource)
```

`definition_json` 保留应用默认值后的原始声明结构，包括 `prompt.file` 引用；它不保留原文件的
排版和字节表示。`.spec` 属性每次解析出独立的 `AgentSpec` / `TeamSpec` 副本，修改副本不会改写
已加载记录或编译结果。外部 Prompt 在加载时即捕获；编译已加载记录不重新读取文件。

## 语义快照及哈希

- Agent 语义内容为 `schema_version`、`id`、`description`、解析后的完整 `prompt`、
  `model_profile`、`context`、`allowed_recipients`。没有文件引用或宿主模型对象。
- Agent 在 Team 快照中按 **ID** 排序，独立于加载时的文件名排序。
  接收方顺序保留，并计入语义内容；不把数组当作无序集合处理。
- 每个 Agent 的 SHA-256 输入为上述全部语义内容，不含自身 `content_hash` 和 `source`。
  Team 的输入为版本、ID、入口、协作策略、运行预算和完整 Agent 数组；子 Agent 的哈希也包含其中。
  Team 同样排除自身哈希和来源。
- 规范编码为 `json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`
  的 UTF-8 字节，然后 SHA-256。默认值先由类型应用，数值先由类型规范化。
- 本机绝对来源路径、`agents_dir`、Agent 文件名、Prompt 文件路径均不参与语义哈希。
  复制可解析的定义包、改文件名或改变目录布局但保持解析后的语义内容不变，哈希不变。
  绝对引用本身不会因复制目录而自动重写，仍按实际引用目标解析。
- 内联和文件 Prompt 正文相同，语义哈希相同。Prompt、角色 ID/说明、档案名、上下文、协作边或
  团队策略改变，会改变相应 Agent 或 Team 的哈希。Prompt 文本不做 Unicode 或换行归一化。
- 解析后 Spec、策略、来源均冻结，集合均为元组。原始声明记录与本机来源单独保留，
  不进入 `ResolvedTeamSpec.model_dump_json()` 的可移植语义快照。

离线恢复类型边界无需原定义文件：

```python
from agent_harness.conversation import ResolvedTeamSpec

restored = ResolvedTeamSpec.model_validate_json(snapshot)
```

该接口校验类型与哈希格式，**不重新计算哈希或重新校验宿主档案**。
持久化会话封装、恢复完整性验证与运行服务重新注入在后续阶段实现；本阶段没有新增存储系统。

## 失败诊断

`DefinitionError(ValueError)` 的 `.issues` 是不可变 `tuple[DefinitionIssue, ...]`。
每个 `DefinitionIssue` 为冻结数据类：

```python
DefinitionIssue(
    path: str, field: tuple[str | int, ...], code: str, message: str,
    related_path: str | None = None, line: int | None = None, column: int | None = None,
)
```

`path` 定位定义文件，`field` 定位字段或数组下标，`related_path` 定位引用文件或冲突文件。
错误字符串形如 `.../alpha.agent.json $.prompt.file [prompt_read_error] ... (reference: .../instruction.md)`。
这些错误独立于原有模型供应商错误类型，旧公开异常保持兼容。

| 分类代码 | 含义 |
| --- | --- |
| `definition_read_error` / `invalid_path` | 定义文件不可读取或路径不能规范化 |
| `invalid_json` / `duplicate_json_field` | 坏 JSON、过深嵌套或重复字段 |
| `non_finite_number` / `invalid_unicode` | 非法数值或 Unicode |
| `schema_validation` | 类型契约不通过，说明中仅保留 Pydantic 错误类别 |
| `agents_dir_not_directory` / `directory_read_error` / `empty_agents_dir` | Agent 目录不存在、不可访问或没有定义 |
| `prompt_read_error` / `empty_prompt` | Prompt 文件不可读或正文空白 |
| `duplicate_agent_id` / `missing_entry_agent` | 角色身份冲突或入口不存在 |
| `unknown_recipient` / `unknown_model_profile` | 接收方不存在或宿主未提供模型档案 |

诊断不保留原始 JSON、Prompt、字段值、宿主档案值、Pydantic 输入/上下文或系统异常文本。
加载入口抑制底层异常链的展示；仍保留必需的文件、字段和行列位置。
