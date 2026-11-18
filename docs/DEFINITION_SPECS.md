# 第 01 步：版本 1 定义契约

`agent_harness.conversation.specs` 中的 Pydantic 类型是定义的唯一来源。
`schemas/agent.schema.json` 和 `schemas/team.schema.json` 是从这些类型生成的
JSON Schema（Draft 2020-12），不得单独修改。本阶段提供结构解析与校验；
文件加载、跨文件引用校验、编译及模型调用由后续阶段实现。

## 通用规则

- `schema_version` 的默认值为字符串 `"1"`，也只接受该值；数字 `1` 不合法。
- 所有对象（包括嵌套对象和 Prompt）禁止未知字段。字段严格校验，不把字符串转成数值，
  不把布尔值转成整数；必填或有默认值的字段均不接受显式 `null`。
- Agent ID、Team ID、入口 ID 和接收方 ID 共用规则：`^[a-z][a-z0-9_]{0,63}$`，
  即 1–64 个 ASCII 字符，以小写字母开头，后续只能是小写字母、数字或下划线。
- 非空字符串必须至少含一个非空白字符；不裁剪或改写原始内容。
- 定义只保存宿主模型档案的名称。不存在 API Key、客户端或连接配置字段。
  凭据由后续运行服务从环境或外部注入，不能放入定义、来源或快照。
- JSON Schema 的 `default` 是说明性元数据；应用默认值由 Pydantic 完成。
  非有限数字不是标准 JSON 数字，类型校验还会明确拒绝 `NaN`、无穷及数值溢出。

## AgentSpec

| 字段 | 类型和约束 | 省略时 |
| --- | --- | --- |
| `schema_version` | 字符串，固定为 `"1"` | `"1"` |
| `id` | 合法 ID | 必填 |
| `description` | 非空字符串，用于角色说明 | 必填 |
| `prompt` | `InlinePrompt` 或 `FilePrompt`，见下文 | 必填 |
| `model_profile` | 非空档案名称；本阶段不检查宿主是否已配置 | `"default"` |
| `context` | `ContextSpec` 对象 | 使用下列全部默认值 |
| `context.history` | 仅 `"none"` / `"user_visible"` | `"user_visible"` |
| `context.max_chars` | 严格正整数，输入字符预算，不是精确 token 上限 | `24000` |
| `collaboration` | `AgentCollaborationSpec` 对象 | `{"allowed_recipients": []}` |
| `collaboration.allowed_recipients` | 不重复的合法 ID 数组，保留顺序 | `[]` |

`prompt` 只接受 `{"text": "非空正文"}` 或 `{"file": "../prompts/alpha.md"}`。
两项同时出现（即使其中一项为 `null`）、两项都缺失、空白内容或额外字段均被拒绝。
模型通过两个封闭对象的联合类型表达互斥规则，因此导出的 `anyOf` 同样拒绝双选和未选。

`file` 当前是非空路径字符串。后续加载器相对 Agent 定义文件定位它，读取 UTF-8 正文，
并再次检查正文非空；本阶段接受文件引用不表示文件已经读取或存在。
同理，接收方存在性、入口存在性、模型档案存在性和协作图检查留给第 02 步。
本阶段不禁止自引用或循环，也不根据任何角色名称推断权限或审核流程。

## TeamSpec

| 字段 | 类型和约束 | 省略时 |
| --- | --- | --- |
| `schema_version` | 字符串，固定为 `"1"` | `"1"` |
| `id` | 合法 ID | 必填 |
| `agents_dir` | 非空目录路径字符串；后续相对 Team 定义文件解析 | `"agents"` |
| `entry_agent` | 合法 ID | 必填 |
| `collaboration` | `TeamCollaborationSpec` 对象 | 使用下列全部默认值 |
| `collaboration.mode` | 仅 `"delegation"` | `"delegation"` |
| `collaboration.max_depth` | 严格非负整数；入口深度为 0，每次委托加 1 | `3` |
| `runtime` | `RuntimeSpec` 对象 | 使用下列全部默认值 |
| `runtime.max_model_calls_per_turn` | 严格正整数；全体角色共享每轮额度 | `8` |
| `runtime.timeout_seconds` | 有限正数，接受 JSON 整数或小数 | `120.0` |

`max_depth=0` 合法，表示仅允许入口调用、不允许委托。深度为 3 的角色可以答复，
不可再委托到深度 4。以上是供后续调度器执行的契约，本阶段不实现调度。
`timeout_seconds` 是整轮共享期限，不随委托重置，也不暗示自动重试。

## 使用与可复现导出

在已安装本项目的环境中：

```python
from agent_harness.conversation import AgentSpec, TeamSpec

agent = AgentSpec.model_validate({
    "id": "alpha",
    "description": "与用户交流并按需咨询协作者",
    "prompt": {"text": "理解用户的问题，必要时向允许的角色咨询。"},
    "collaboration": {"allowed_recipients": ["beta"]},
})
file_agent = AgentSpec.model_validate_json('''{
    "id": "beta",
    "description": "提供补充意见",
    "prompt": {"file": "../prompts/beta.md"}
}''')
team = TeamSpec.model_validate({"id": "sample_team", "entry_agent": "alpha"})
```

从仓库根目录执行（本地已有 `.venv`）：

```sh
.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas
.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check
```

`--output` 相对当前工作目录解析，不依赖源码树；默认 `./schemas`。
普通导出覆盖这两个生成文件，输出固定缩进的 UTF-8 JSON。
`--check` 检查内容及格式是否完全一致，缺失或过期返回退出码 1，且不修改文件。

程序接口：

```python
definition_schemas() -> dict[str, dict[str, Any]]
export_schemas(output_dir: str | Path, *, check: bool = False) -> tuple[Path, ...]
```

二者位于 `agent_harness.conversation.export_schemas`。前者直接返回两个类型的
`model_json_schema()`；后者导出文件，校验失败抛出 `ValueError`，文件错误保留 `OSError`。
对外解析接口使用 Pydantic 现有 `model_validate` / `model_validate_json`，失败抛出
`pydantic.ValidationError`；错误文本隐藏输入值，但不应主动记录原始输入或完整错误载荷。

## 原始定义与解析后边界

原始 `AgentSpec` / `TeamSpec` 保留用户声明的结构；本阶段未提供 Loader 或 Compiler。
另定义以下不可变输出类型，供第 02 步编译器构造，不能将原始文件引用直接作为运行 Prompt：

```python
DefinitionSource(*, definition_path: str, prompt_path: str | None = None)

ResolvedAgentSpec(*,
    schema_version: Literal["1"] = "1",
    id: str, description: str, prompt: str, model_profile: str,
    context: ContextSpec, allowed_recipients: tuple[str, ...], content_hash: str,
    source: DefinitionSource | None = None,
)

ResolvedTeamSpec(*,
    schema_version: Literal["1"] = "1",
    id: str, entry_agent: str, collaboration: TeamCollaborationSpec,
    runtime: RuntimeSpec, agents: tuple[ResolvedAgentSpec, ...], content_hash: str,
    source: DefinitionSource | None = None,
)
```

- `prompt` 是解析后的完整非空正文，`allowed_recipients` 是不可变元组。
  `model_profile` 仍只是档案名称，不持有活跃客户端。
- `content_hash` 必填，格式是 64 个小写十六进制字符。规范化与 SHA-256 计算由第 02 步实现，
  本阶段仅检查格式，不生成虚构哈希或宣称已经编译。
- 解析后对象、策略及来源对象均冻结；嵌套集合使用元组，没有可供外部修改的列表或字典。
  `model_dump()` 返回的独立数据不能改写执行配置。原始定义不承诺不可变。
- `source` 供本机诊断，路径规范化由后续加载器负责。它从 `model_dump()` / `model_dump_json()`
  中排除，不参与可移植语义快照及内容哈希；需要保留来源时单独保存
  `source.model_dump()`。移动目录不应改变后续语义哈希。
- Team 的语义快照嵌入完整 Agent 元组，不依赖 `agents_dir` 重新读取原始定义。
  同时保存原始 AgentSpec / TeamSpec 及来源记录的快照封装留给后续阶段。
  `ResolvedTeamSpec.model_validate_json(snapshot)` 可恢复类型边界，无需读文件。
  跨文件和跨角色一致性由后续 Validator / Compiler 保证。

本阶段不调整旧公开导入、AgentPair 审核流程、ReAct、工具、模型适配和依赖版本。
发行包版本保持 `0.1.0`；最终 wheel 资源打包及源码外安装验收在第 10 步执行。
