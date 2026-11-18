# Agent Harness 实施状态

本文件按阶段追加实际实现与验证记录，计划中的接口不视为已实现。

## 2026-11-18 · 第 01 步：定义契约与回归基线

**状态：已完成并通过本阶段验收。第 02 步尚未实施，等待用户下一步指令。**

### 实际基线

- 当前发行包为 `agent-harness 0.1.0`，`.venv` 是指向本工作目录的 editable 安装。
  实际导入位置为本目录的 `src/agent_harness/__init__.py`。
- 验证环境：Python `3.13.1`、Pydantic `2.14.3`、httpx `0.28.1`、Langfuse `4.18.0`。
  `pyproject.toml` 仍要求 Python 3.10+，本阶段未修改依赖或发行版本。
- 改动前执行 `LANGFUSE_TRACING_ENABLED=false .venv/bin/python -I -m unittest discover -s tests -q`：
  **169 项通过，耗时 1.359 秒**。
- `git status --short` 实际失败（退出码 128，`not a git repository`），工作目录没有 `.git`。
  未初始化仓库、提交或推送；保留此限制。未发现适用的 `AGENTS.md`。
- 变更前的原有测试 ID、56 个文件的 SHA-256 及安装信息保存在
  [step01-baseline.json](../.verification/step01-baseline.json)。
  变更后核对：原有 169 个测试 ID 均保留；旧源码、测试、示例、依赖与实施计划文件均未改动；
  已存在文件中只修改了 `README.md`，增加新契约文档入口。

### 实际交付文件

- `src/agent_harness/conversation/specs.py`：严格原始定义、策略子类型及不可变解析后类型边界。
- `src/agent_harness/conversation/__init__.py`：新命名空间公开导出四个主要类型。
- `src/agent_harness/conversation/export_schemas.py`：从类型导出及检查 JSON Schema 的程序接口和模块入口。
- `schemas/agent.schema.json`、`schemas/team.schema.json`：类型模型生成的 Draft 2020-12 Schema。
- `tests/test_conversation_specs.py`：27 项离线契约与失败路径测试。
- [DEFINITION_SPECS.md](DEFINITION_SPECS.md)：字段、默认值、示例、解析后边界和导出命令；
  `README.md` 增加链接。本文件追加本条阶段记录。
- `.verification/step01-*.log` 和
  [step01-final-verification.json](../.verification/step01-final-verification.json)：实际执行日志及结果。

### 已完成的接口及定义选择

公开类型可从 `agent_harness.conversation` 导入；全部具体类型位于
`agent_harness.conversation.specs`。以下为字段签名，关键字参数通过 Pydantic 构造、
`model_validate(data)` 或 `model_validate_json(json_data)` 验证，结构错误抛出 `ValidationError`：

```python
AgentSpec(*,
    schema_version: Literal["1"] = "1",
    id: RoleId, description: NonBlankText, prompt: InlinePrompt | FilePrompt,
    model_profile: NonBlankText = "default",
    context: ContextSpec = ContextSpec(),
    collaboration: AgentCollaborationSpec = AgentCollaborationSpec(),
)
TeamSpec(*,
    schema_version: Literal["1"] = "1",
    id: RoleId, agents_dir: NonBlankText = "agents", entry_agent: RoleId,
    collaboration: TeamCollaborationSpec = TeamCollaborationSpec(),
    runtime: RuntimeSpec = RuntimeSpec(),
)

InlinePrompt(*, text: NonBlankText)
FilePrompt(*, file: NonBlankText)
ContextSpec(*, history: Literal["none", "user_visible"] = "user_visible", max_chars: int = 24000)
AgentCollaborationSpec(*, allowed_recipients: list[RoleId] = [])
TeamCollaborationSpec(*, mode: Literal["delegation"] = "delegation", max_depth: int = 3)
RuntimeSpec(*, max_model_calls_per_turn: int = 8, timeout_seconds: float = 120.0)

DefinitionSource(*, definition_path: NonBlankText, prompt_path: NonBlankText | None = None)
ResolvedAgentSpec(*,
    schema_version: Literal["1"] = "1",
    id: RoleId, description: NonBlankText, prompt: NonBlankText, model_profile: NonBlankText,
    context: ContextSpec, allowed_recipients: tuple[RoleId, ...], content_hash: ContentHash,
    source: DefinitionSource | None = None,
)
ResolvedTeamSpec(*,
    schema_version: Literal["1"] = "1",
    id: RoleId, entry_agent: RoleId, collaboration: TeamCollaborationSpec,
    runtime: RuntimeSpec, agents: tuple[ResolvedAgentSpec, ...], content_hash: ContentHash,
    source: DefinitionSource | None = None,
)
```

- `RoleId` 规则为 `^[a-z][a-z0-9_]{0,63}$`，Agent/Team/入口/接收方使用同一规则。
  `NonBlankText` 为含非空白字符的严格字符串，保留原始内容。
- Agent 必填 `id`、`description`、`prompt`；Team 必填 `id`、`entry_agent`。
  其他原始字段及嵌套字段使用上述默认值，全部写入生成 Schema 和说明文档。
- Prompt 使用两个封闭对象的联合类型，严格保证 `text` / `file` 只选一项，
  不接受空白内容、`null` 或未知字段。文件引用当前只验证字符串，不读取文件。
- 接收方是唯一的合法 ID 数组；`max_chars`、调用次数必须为严格正整数；
  `max_depth` 为严格非负整数，入口深度为 0、每次委托加 1，0 表示禁止委托。
  超时接受有限正数，拒绝布尔、数值字符串、`NaN`、正负无穷和溢出。
- 所有对象禁止未知字段；没有任何凭据或客户端字段。模型档案仅存名称。
  原有 `agent_harness` 顶层公开导入及审核、ReAct、工具行为保持兼容。
- 解析后类型使用完整 Prompt、冻结策略和元组，嵌套集合不可变；
  `content_hash` 必须是 64 位小写十六进制字符串，当前只验证格式。
  `source` 是独立的本机诊断数据，从语义 `model_dump()` / `model_dump_json()` 排除；
  可单独保存 `source.model_dump()`。解析后语义快照能经 `model_validate_json()` 恢复。

Schema 程序接口位于 `agent_harness.conversation.export_schemas`：

```python
definition_schemas() -> dict[str, dict[str, Any]]
export_schemas(output_dir: str | Path, *, check: bool = False) -> tuple[Path, ...]
main(argv: list[str] | None = None) -> int
```

`definition_schemas()` 直接使用 `AgentSpec.model_json_schema()` / `TeamSpec.model_json_schema()`，
没有第二套字段清单。普通导出写入 UTF-8 JSON；`check=True` 对缺失或过期文件抛出 `ValueError`，
且不写文件。模块入口检查失败退出 1，正常退出 0。使用方法：

```sh
.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas
.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check
```

### 实际验证结果

以下测试和示例均设置 `LANGFUSE_TRACING_ENABLED=false`，使用离线替身，无模型网络请求或密钥要求。

| 实际命令 | 结果 |
| --- | --- |
| `.venv/bin/python -I -m unittest discover -s tests -p test_conversation_specs.py -v` | 27 项通过，0.465 秒 |
| `.venv/bin/python -I -m unittest discover -s tests -q` | **196 项通过，1.798 秒**，包含全部原有 169 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0；`3 * 2 = 6`，保留输入审核→工具→草稿→输出审核→结果顺序 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0；2 次工具、2 次输出审核；预算 `[2, 1, 1, 0]`，交付修订后的草稿 |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas` | 两份 Schema 已实际生成 |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份文件与当前模型生成结果完全一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，`No broken requirements found.` |
| 对新增源码与测试执行 `ast.parse(..., feature_version=(3, 10))` | Python 3.10 语法检查通过 |
| 校验原文件 SHA-256 和原有测试 ID 集合 | 原有测试和源码未被修改，覆盖未删减 |

新增测试覆盖：两类 Prompt；双选/未选/空白/错类型/未知字段；非法版本；全部 ID 位置；
上下文选项；重复接收方；非整数、布尔、非有限及溢出预算；不支持的协作模式；
Schema 的默认值、约束及精确再生成；源码目录之外的导出命令；过期文件检查失败且不覆写；
解析后对象的嵌套不可变性和不含本机路径的序列化恢复。

**未运行：** 真实模型在线评测（本阶段不涉及模型调用）；Python 3.10 实际解释器运行
（当前可用验证环境为 3.13.1，语法检查不能代替该运行验证）；最终 wheel 构建及源码外安装验收
（留至第 10 步）。未新增运行依赖，没有将缺少在线条件当作离线成功证据。

### 第 02 步衔接信息

- Loader/Validator/Compiler 尚不存在；不要将本阶段的结构解析当作定义包已经成功加载。
  尚未实现目录扫描、UTF-8 Prompt 文件读取、路径规范化、重复 JSON 字段检测、
  Agent ID 唯一性、入口/接收方/宿主模型档案存在性校验。
- 编译器应构造上述解析后类型，采用元组存放 Agent 和接收方，并保留独立原始定义及来源记录。
  使用规范化语义内容计算真实 SHA-256，排除绝对路径与来源元数据，验证复制目录后的哈希一致性。
  `ResolvedTeamSpec` 本身不替代跨文件 Validator。
- `model_profile="default"` 是名称默认值，档案由宿主注入；本阶段没有凭据解析或模型实例化。
  允许协作图循环，其运行约束在后续调度阶段执行。
- Schema 字段若变化，修改类型后使用同一导出入口再生成，并运行新增测试及完整回归。
  最终发行阶段需要落实 Schema 资源打包和源码外验收；不要把源码 Schema 路径假定为已安装资源。

本阶段没有实现文件加载、Factory、Registry、CLI 对话、调度或持久化，也没有领域判断。
等待用户发送下一阶段。
