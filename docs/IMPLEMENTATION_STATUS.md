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

## 2026-11-18 · 第 02 步：定义加载、引用校验与编译

**状态：已完成并通过本阶段验收。仅实施第 02 步，第 03 步尚未开始。**

### 前序接口与基线

- 已重新读取通用要求、第 01 步契约、第 02 步说明、实施计划、依赖配置及上述历史记录，
  核对实际 `AgentSpec`、`TeamSpec`、`DefinitionSource`、`ResolvedAgentSpec`、`ResolvedTeamSpec`。
  开始时尚无 Loader / Validator / Compiler。未发现适用的 `AGENTS.md`。
- Git 基线为 `main`，提交 `aae64e7151509582c1cfb4067562d8e779603ab8`，开始时工作区干净、
  与 `origin/main` 一致。第 01 步记录中缺少 Git 的情况是当时历史，本阶段开始时已完成仓库初始化。
- 实际验证环境仍为 Python `3.13.1`、Pydantic `2.14.3`，发行包及依赖未变。
  改动前完整离线回归 **196 项通过，1.821 秒**。
- 本阶段基线的原有文件 SHA-256、测试 ID、Git HEAD 和实际结果保存在
  [step02-baseline.json](../.verification/step02-baseline.json) 及
  [step02-baseline-tests.log](../.verification/step02-baseline-tests.log)。

### 实际变更

- 新增 `conversation/loader.py`：UTF-8 文件读取、严格 JSON、顶层 Agent 文件扫描、相对路径与
  Prompt 解析、来源路径规范化，以及冻结的加载记录。
- 新增 `conversation/validation.py`：复用现有类型的 `SchemaValidator`，及汇总跨文件错误的
  `TeamValidator`。模型档案仅由宿主传入名称清单，不验证凭据或网络。
- 新增 `conversation/compiler.py`：强制引用校验后编译完整不可变 Spec，生成实际 SHA-256，
  提供一站式 `load_definition()`。
- 新增 `conversation/errors.py`：`DefinitionError` / `DefinitionIssue`，以固定说明和文件、字段、
  行列位置报告失败，避免包含输入值或底层异常文本。
- 扩展 `conversation/__init__.py` 导出上述入口；`specs.py` 仅更新编译器说明文本，
  第 01 步字段、默认值和导出 Schema 均未改变。
- 新增 `tests/test_definition_loading.py`，包含 37 项有意义的成功与失败路径测试。
- 新增 [DEFINITION_LOADING.md](DEFINITION_LOADING.md)，同步更新 `README.md` 和
  [DEFINITION_SPECS.md](DEFINITION_SPECS.md) 的当前实现说明；本条记录追加于历史之后。
- `.verification/step02-*.log` 及
  [step02-final-verification.json](../.verification/step02-final-verification.json) 保存实际验证结果。

### 已实现接口

以下对象均可从 `agent_harness.conversation` 导入：

```python
DefinitionLoader(schema_validator: SchemaValidator | None = None)
DefinitionLoader.load(team_path: str | Path) -> LoadedTeamDefinition

SchemaValidator.validate_agent(data: object, *, path: str | Path) -> AgentSpec
SchemaValidator.validate_team(data: object, *, path: str | Path) -> TeamSpec

TeamValidator(model_profiles: Iterable[str])
TeamValidator.validate(definition: LoadedTeamDefinition) -> None

SpecCompiler.compile(definition: LoadedTeamDefinition, *, model_profiles: Iterable[str]) -> ResolvedTeamSpec
load_definition(team_path: str | Path, *, model_profiles: Iterable[str]) -> ResolvedTeamSpec

LoadedAgentDefinition(definition_json: str, prompt: str, source: DefinitionSource)
LoadedTeamDefinition(definition_json: str, agents: tuple[LoadedAgentDefinition, ...], source: DefinitionSource)

DefinitionIssue(
    path: str, field: tuple[str | int, ...], code: str, message: str,
    related_path: str | None = None, line: int | None = None, column: int | None = None,
)
DefinitionError(issues: tuple[DefinitionIssue, ...])  # ValueError 子类；.issues 为元组
```

用法：

```python
from agent_harness.conversation import load_definition

team = load_definition("/path/to/definitions/team.json", model_profiles={"default"})
snapshot = team.model_dump_json()
```

`DefinitionLoader.load()` 返回结构与 Prompt 已验证的加载记录；跨文件引用尚未验证。
`SpecCompiler.compile()` 必定再次执行 `TeamValidator`，全部引用通过后才创建解析后 Spec。
`load_definition()` 串联完整流程，不创建 Agent 或模型客户端。

加载记录为冻结数据类，原始声明以 JSON 字符串捕获，`.spec` 每次返回独立类型副本；
调用者修改原始声明副本或序列化结果无法改写已捕获及已编译的执行配置。
原始 JSON 保存应用默认值后的结构及 Prompt 文件引用，不承诺保留原文件排版。

### 定义与编译约定

- 未新增或修改可序列化定义字段、Schema 版本和默认值。所有合法角色名、数量与协作边仍来自定义。
- 入口是具体 JSON 文件。`agents_dir` 相对 Team 文件解析；只扫描目录顶层匹配
  `*.agent.json` 的文件，按文件名排序。其他 JSON、Markdown、子目录及嵌套定义不创建角色。
- ID 取自声明。Prompt 相对所在 Agent 文件解析并读取 UTF-8 正文，保留空白及 CRLF，拒绝空白文件。
  路径支持相对/绝对引用和 `..`，规范化符号链接，不做环境变量或 `~` 展开；错误保留定义与目标位置。
  已存在目标先严格解析、缺失目标再回退非严格规范化，兼容 Python 3.13 的符号链接循环行为变化。
- JSON 各层重复字段、坏 JSON、非对象定义、非有限数字、溢出及非法 Unicode 明确拒绝。
  独立 Agent 文件错误按扫描顺序汇总；结构全部有效后，再汇总重复 ID、入口、接收方、模型档案错误。
- 宿主 `model_profiles` 必填，接受名称迭代器/集合/映射键，忽略映射值。
  未提供 `default` 时不会自动补档案。循环、自引用及不连通图合法。
  不将深度与调用次数等不同维度的预算大小关系作为额外限制。
- Agent 哈希输入为其全部运行语义（版本、ID、说明、完整 Prompt、档案名、上下文、接收方），
  排除自身哈希和来源。Team 哈希输入包含团队运行语义和完整 Agent 数组（含子 Agent 哈希），
  排除自身哈希及来源。Agent 数组按 ID 排序，接收方保留声明顺序。
- 统一使用排序键、无额外分隔空白、`ensure_ascii=False`、`allow_nan=False` 的 JSON UTF-8 字节计算 SHA-256。
  默认值及数值先由类型应用。文件名、目录路径、Prompt 路径和来源不参与语义哈希；
  复制可解析的包、重命名文件、改变目录布局或以相同正文切换内联/文件 Prompt，哈希保持一致。
- 解析后模型嵌套结构全部冻结，无客户端、凭据或可变列表/字典。
  本机来源通过 `.source` 单独诊断，语义序列化排除来源。
  加载后编译不再读文件，`ResolvedTeamSpec.model_validate_json(snapshot)` 可以离线恢复类型边界。
  该类型解析不自动重算哈希或检查当前宿主档案；会话恢复完整性验证留给后续阶段。

### 实际验证

测试和示例均设置 `LANGFUSE_TRACING_ENABLED=false`，未请求真实模型。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -I -m unittest discover -s tests -p test_definition_loading.py -v` | **37 项通过，0.064 秒** |
| `.venv/bin/python -I -m unittest discover -s tests -p test_conversation_specs.py -q` | 原契约测试 **27 项通过，0.474 秒** |
| `.venv/bin/python -I -m unittest discover -s tests -q` | **233 项通过，1.925 秒**，保留本阶段前全部 196 项及最初 169 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0，原工具与独立审核流程保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0，2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份 Schema 与当前类型精确一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，`No broken requirements found.` |
| `ast.parse(..., feature_version=(3, 10))` | 全部 conversation 源码及新增测试的 Python 3.10 语法检查通过 |
| `git diff --check` | 通过 |
| 原文件 SHA-256 / 原测试 ID 集合核对 | 旧测试和旧运行源码未改，全部 196 个原测试 ID 保留 |

新增覆盖包括：内联及外置 UTF-8 Prompt、相对/绝对路径、CRLF、规范化及符号链接、
扫描排序与无关文件、空目录、读取/权限失败、非法 UTF-8、路径循环、空白正文、坏 JSON 与行列、
嵌套重复字段、非有限及溢出数值、错误聚合、重复 ID、缺失引用、宿主档案注入、循环图、
调用预算独立性、哈希复算、复制与重命名不变性、语义变更传播、深层不可变性及删除源文件后的恢复。
还明确拦截 HTTP 客户端构造、模型生成与档案配置方法，确认成功/失败链路均为 **0 次模型调用**。

**未运行：** 真实模型在线评测（本阶段没有模型运行路径）；Python 3.10 实际解释器验证
（当前环境为 3.13.1，仅已通过 3.10 语法检查）；最终 wheel 构建及源码外安装验收
（仍留至第 10 步）。本次未提交或推送 Git 改动。

### 第 03 步衔接

- Factory 可以直接遍历 `ResolvedTeamSpec.agents`，把每个 `ResolvedAgentSpec` 交给统一 Runner。
  `agent.id`、完整 Prompt、档案名、上下文和允许接收方已就绪，但尚未绑定模型客户端。
- 运行服务需由宿主独立注入；类型中的 `model_profile` 只有名称，加载器没有保管或配置模型服务。
- 不可把读取原始文件作为恢复的前提：语义快照已含完整 Prompt，来源单独保存。
  宿主档案重绑定、哈希完整性验证及会话生命周期仍需在相应后续阶段落实。
- Factory、Registry、AgentRunner、动作协议、CLI、递归调度及会话存储均未在本阶段实现。
  旧 AgentPair / ReAct / 工具及供应商入口保留兼容。

等待用户发送下一阶段。

## 2026-11-18 · 第 03 步：Agent Factory、注册表与单角色调用

**状态：已完成并通过本阶段验收。仅实施第 03 步，未开始第 04 步。**

### 前序核对与实际变更

- 已读取通用要求、第 01 步契约、第 03 步说明、实施计划、依赖和历史状态；
  核对前两步实际提供的加载、校验、编译及解析后 Spec。未发现适用的 `AGENTS.md`。
- 开始时已有第 02 步未提交的工作区变更，已全部保留；Git HEAD 仍为
  `aae64e7151509582c1cfb4067562d8e779603ab8`，本阶段未提交或推送。
- 改动前完整离线基线 **233 项通过，1.896 秒**。原 71 个文件的校验值和全部测试 ID 保存在
  [step03-baseline.json](../.verification/step03-baseline.json)，执行输出在
  [step03-baseline-tests.log](../.verification/step03-baseline-tests.log)。
- 新增 `conversation/factory.py`：运行服务映射、共享/自有资源绑定、Factory 单实例及团队初始化，
  复用现有供应商的 `open_provider()`，支持初始化失败与取消回滚。
- 新增 `conversation/registry.py`：每会话独立注册、重复角色/实例检查、接收方目录、查找及关闭。
- 新增 `conversation/agent.py`：一次模型调用、当前角色 Prompt 与最小协议、权限检查、超时/取消和资源释放。
- 新增 `conversation/messages.py`：严格冻结的输入/动作类型、由类型生成的响应 Schema 和严格解析器。
- 扩展 `conversation/errors.py` 及 `conversation/__init__.py` 导出；原 DefinitionError 行为不变，
  旧顶层公开接口、供应商、AgentPair、ReAct、工具和依赖文件均未修改。
- 新增 `tests/test_conversation_actions.py` 和 `tests/test_conversation_agents.py`，共 40 项测试；
  新增 [CONVERSATION_AGENTS.md](CONVERSATION_AGENTS.md)，更新 README 及两份定义使用说明的当前实现链接。

### 已完成接口

主要接口可从 `agent_harness.conversation` 导入，均使用现有 `LLMClient` / `ProviderSettings`：

```python
RuntimeServices(
    model_profiles: Mapping[str, LLMClient] | None = None, *,
    owned_profiles: Mapping[str, Callable[[], AsyncContextManager[LLMClient]]] | None = None,
)
RuntimeServices.profile_names -> frozenset[str]
open_provider(settings: ProviderSettings | None = None)  # 异步上下文管理器，yield LLMClient

AgentFactory(*, instance_id_factory: Callable[[], str] | None = None)
await AgentFactory.create(resolved_spec: ResolvedAgentSpec, runtime_services: RuntimeServices) -> AgentRunner
await AgentFactory.create_registry(
    team_spec: ResolvedTeamSpec, runtime_services: RuntimeServices, *, session_id: str | None = None,
) -> AgentRegistry

AgentRegistry(session_id: str | None = None)
AgentRegistry.register(agent: AgentRunner) -> None
AgentRegistry.get(agent_id: str) -> AgentRunner
AgentRegistry.recipient_catalog(agent_id: str) -> tuple[RecipientInfo, ...]
await AgentRegistry.aclose() -> None

await AgentRunner.run(request: AgentCallInput) -> AgentAction
await AgentRunner.aclose() -> None

AgentCallInput(*, task: NonBlankText, budget: CallBudget, messages: tuple[CollaborationMessage, ...] = ())
CallBudget(*, remaining_model_calls: int, remaining_seconds: float, depth: int, max_depth: int)
CollaborationMessage(*, sender: RoleId, recipient: RoleId, content: NonBlankText)
RecipientInfo(*, id: RoleId, description: NonBlankText)

ReplyAction(*, action: Literal["reply"], content: NonBlankText)
DelegateAction(*, action: Literal["delegate"], recipient: RoleId, content: NonBlankText)
AgentAction = ReplyAction | DelegateAction
action_schema(allowed_recipients: Iterable[str] | None = None) -> dict
parse_action(raw: str, *, allowed_recipients: Iterable[str] | None = None) -> AgentAction
```

最短调用链（异步函数内）：

```python
services = RuntimeServices({"default": client})
team = load_definition("/path/to/definitions/team.json", model_profiles=services.profile_names)
registry = await AgentFactory().create_registry(team, services)
async with registry:
    action = await registry.get(team.entry_agent).run(AgentCallInput(
        task="当前任务",
        budget=CallBudget(remaining_model_calls=8, remaining_seconds=120, depth=0, max_depth=3),
    ))
```

完整离线/真实模型注入用法、异常和资源所有权见 [CONVERSATION_AGENTS.md](CONVERSATION_AGENTS.md)。

### 契约与资源决策

- 原 AgentSpec / TeamSpec 版本、字段、默认值及两份定义 Schema **未变**。
  动作协议独立于旧 ReAct，类型、供应商响应 Schema 和解析器来自同一套严格动作模型。
- `action` 必填；`content` 必须是非空严格字符串；delegate 必须有合法接收方。
  reply 禁止任何 recipient 字段，包括 `null`。坏 JSON、重复字段、未知动作、额外/缺失字段、
  非有限及溢出数字、非法 Unicode、Markdown 包裹与尾随内容均失败，不修补、不重试、不伪造成功。
- Runner 的 `agent_id` 保留定义 ID，`instance_id` 默认每次生成独立 UUID；生成器可注入。
  Registry 的会话 ID 可由宿主传入或默认生成；注册表没有全局共享状态。
- Runner 必须注册后才能调用。同一实例不能绑定另一个 Registry；重复 ID 不替换原注册。
  模型不能在运行时创建角色或安装新角色，单次输入的接收方目录由 Registry 和冻结的允许边构建。
- 系统指令为完整原始 Prompt 加 `"\n\n" + ACTION_PROTOCOL`；任务与显式消息留在数据载荷。
  载荷包含当前角色 ID、任务、消息、允许的已注册接收方说明和预算；不会自动加入其他对话历史。
  每次调用创建独立载荷与 Schema，模型客户端修改它们不能改变冻结权限或影响后续调用。
- `remaining_model_calls` 为包含本次的正整数；`remaining_seconds` 为有限正数；
  `0 <= depth <= max_depth`。仅剩本次调用额度或深度已达上限时，Schema 与解析器均只允许 reply。
  Runner 用 Python 3.10 可用的 `asyncio.wait_for` 约束单次调用时间；全局计数由后续 Runtime 管理。
- 共享客户端不被 Factory、Runner 或 Registry 关闭。自有档案采用每实例新的异步上下文资源租约；
  默认 `open_provider` 复用 Gemini/DeepSeek 选择及配置检查，拥有并关闭独立 HTTP 客户端。
  初始化本身无模型请求；缺少配置在真正请求时仍抛出原有 `AINotConfigured`，不会自动切到模拟模型。
- 团队创建先预检再装配；获取资源后构造失败、后续角色初始化失败、注册失败及取消都会回滚资源。
  关闭先取消活跃调用再释放自有资源，重复/并发关闭不重复释放；一个资源清理失败或自身取消不跳过其他 Agent。
  等待关闭的调用者取消不会中断独立清理任务，后续可再次等待完成。
- 新错误 `ActionValidationError` / `ActionPermissionError` 继承 `AIProviderError`，
  `AgentCallTimedOut` 继承 `AIUnavailable`；初始化/清理/注册错误使用固定说明，不保存原始输出或异常细节。
  现有供应商错误类型继续传播，其他客户端异常转换为通用 `AIProviderError`。

### 实际验证结果

所有测试和示例均设置 `LANGFUSE_TRACING_ENABLED=false`。新增供应商传输验证使用 `httpx.MockTransport`，
未执行在线请求，也未将传输模拟称为真实模型行为验证。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -I -m unittest discover -s tests -p 'test_conversation_a*.py' -v` | **40 项通过，0.166 秒** |
| `.venv/bin/python -I -m unittest discover -s tests -q` | **273 项通过，2.008 秒**，保留此前全部 233 项及最初 169 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0，旧工具及双审核流程保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0，2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份定义 Schema 与类型精确一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，`No broken requirements found.` |
| `ast.parse(..., feature_version=(3, 10))` | 全部 conversation 源码和新增测试的 Python 3.10 语法检查通过 |
| `git diff --check` | 通过 |
| 原文件 SHA-256 / 原测试 ID 核对 | 原测试、旧核心、前序加载/校验/编译实现和 Schema 均保留，未删减覆盖 |

新增测试覆盖：两类动作及失败载荷、动态 Schema 与权限、精确 Prompt 和元数据注入、
单次调用不递归/不重试、共享模型的角色/会话/并发隔离、载荷篡改不扩大权限、
创建阶段零模型调用、初始化/注册失败与取消回滚、共享客户端所有权、幂等及失败关闭、
调用超时与取消、注册表关闭期间活跃调用处理、两种供应商的真实请求编码和动作解析，
以及已编译定义在删除原文件后创建并调用角色的完整衔接。

实际日志为 `.verification/step03-*.log`，机器可读结果为
[step03-final-verification.json](../.verification/step03-final-verification.json)。
验证环境仍为 Python `3.13.1`、Pydantic `2.14.3`；依赖和发行版本未改。

**未运行：** 真实模型在线评测（因此未验证真实服务器对动作 Schema 的接受及模型质量）；
Python 3.10 实际解释器运行（仅已通过语法检查）；最终 wheel 构建及源码外安装验收（第 10 步）。

### 第 04 步衔接

- 可直接通过 `AgentFactory.create_registry()` 创建完整会话角色，然后从入口 Runner 发起单次调用。
  输入预算由可信 Runtime 派生，当前不可把示例中的固定数值当作共享计数器。
- Runner 返回的 reply 只结束本次调用，delegate 只表达请求；尚未执行轮次状态、委托递归、
  调用栈、全局计数、会话存储或 CLI。第 04 步遇到 delegate 仍应明确报告协作未实现。
- ContextBuilder、历史选择/裁剪、`max_chars` 计数范围、Session/Turn、同会话活跃轮次控制均留给第 04 步。
  当前 Runner 不保存历史，可为后续显式输入扩展类型；协作消息正文保持数据身份。
- 保留 Registry / Runner 异步关闭契约和共享客户端所有权。后续 Runtime 需在分发动作时再次检查权限、
  注册状态、深度、栈及剩余预算，不能只依赖模型遵循 Schema。

等待用户发送下一阶段。

## 2026-11-18 · 第 04 步：上下文和单 Agent 多轮对话

**状态：已完成并通过本阶段验收。仅实施第 04 步，未开始第 05 步。**

### 实际基线与变更

- 已读取通用要求、第 01 步契约、第 04 步说明、实施计划、依赖配置和历史状态，核对前三步实际接口。
  未发现适用的 `AGENTS.md`。保留原有第 02/03 步未提交改动，Git HEAD 仍为
  `aae64e7151509582c1cfb4067562d8e779603ab8`；本阶段未提交或推送。
- 改动前完整离线回归 **273 项通过，1.928 秒**。78 个原文件的 SHA-256、原测试 ID 与实际结果见
  [step04-baseline.json](../.verification/step04-baseline.json) 和
  [step04-baseline-tests.log](../.verification/step04-baseline-tests.log)。
- 新增 `conversation/context.py`：完整逻辑输入字符预检、按角色策略选择成功历史、按完整旧轮次裁剪，
  以及冻结的 `PreparedContext`。
- 新增 `conversation/sessions.py`：严格冻结的 Session / Turn / TurnResult，异步 SessionStore Protocol，
  完整可用的 InMemorySessionStore，原子活跃轮次与终态转换。
- 新增 `conversation/runtime.py`：Factory 初始化会话角色、入口单次调用、多轮成功历史、明确完成/失败/取消状态，
  同会话忙状态、不同会话并发、期限与资源关闭。
- `messages.py` 为 AgentCallInput 增加默认空元组 history 和 HistoryTurn，协议明确将历史作为数据。
  `agent.py` 调用前统一执行 ContextBuilder；无历史时仍保持原载荷形状。
- 关闭路径改为等待本次操作的完成信号，避免外部关闭取消调用者后又等待其整个任务退出、
  与调用者退出 `async with` 形成循环等待；Runner 与 Runtime 均有实际测试覆盖。
- 扩展新上下文/会话错误及公开导出。新增 `tests/test_conversation_context.py`、
  `tests/test_conversation_runtime.py`，共 37 项测试；原测试未修改。
- 新增 [CONVERSATION_RUNTIME.md](CONVERSATION_RUNTIME.md)，同步更新 README、定义说明及 Agent 调用说明。
  原有 AgentSpec / TeamSpec、定义 Schema、旧核心代码、供应商及依赖均未修改。

### 已实现接口

以下均可从 `agent_harness.conversation` 导入：

```python
ConversationRuntime(
    runtime_services: RuntimeServices, *, store: SessionStore | None = None,
    factory: AgentFactory | None = None, clock: Callable[[], datetime] | None = None,
    monotonic: Callable[[], float] | None = None, id_factory: Callable[[], str] | None = None,
)
await ConversationRuntime.create_session(team: ResolvedTeamSpec) -> Session
await ConversationRuntime.respond(
    session_id: str, message: str, *, messages: tuple[CollaborationMessage, ...] = (),
) -> TurnResult
await ConversationRuntime.close_session(session_id: str) -> None
await ConversationRuntime.aclose() -> None

ContextBuilder.build(
    spec: ResolvedAgentSpec, request: AgentCallInput, *, recipients: tuple[RecipientInfo, ...] = (),
) -> PreparedContext
HistoryTurn(*, user: NonBlankText, assistant: NonBlankText)
# AgentCallInput 新增：history: tuple[HistoryTurn, ...] = ()

Session(*, session_id: NonBlankText, team: ResolvedTeamSpec, created_at: AwareDatetime, closed: bool = False)
TurnResult(*,
    session_id: NonBlankText, turn_id: NonBlankText, status: TurnStatus, started_at: AwareDatetime,
    finished_at: AwareDatetime | None = None, reply: NonBlankText | None = None,
    error_code: NonBlankText | None = None, error_message: NonBlankText | None = None,
)
Turn = TurnResult + user_message: NonBlankText
Turn.result() -> TurnResult
TurnStatus = Literal["running", "completed", "failed", "cancelled"]
```

`PreparedContext` 冻结保存 instruction、payload_json、schema_json 和 history_turns；
`.input_chars` 给出逻辑输入字符数，`.data` / `.schema` 返回独立副本。
`SessionStore` 是可替换的异步接口，默认实现为 `InMemorySessionStore`：

```python
await store.create_session(session: Session) -> None
await store.get_session(session_id: str) -> Session
await store.close_session(session_id: str) -> None
await store.begin_turn(turn: Turn) -> None
await store.finish_turn(turn: Turn) -> None
await store.get_turn(turn_id: str) -> Turn
await store.list_turns(session_id: str) -> tuple[Turn, ...]
```

存储修改必须原子完成；begin_turn 拒绝已有活跃轮次，finish_turn 只允许 running 到一个终态，
不改变原会话、用户消息或开始时间。内存实现保证单事件循环内的原子修改，不声称跨线程或跨进程安全。

使用方法（异步函数内）：

```python
services = RuntimeServices({"default": client})
team = load_definition("/path/to/definitions/team.json", model_profiles=services.profile_names)
async with ConversationRuntime(services) as runtime:
    session = await runtime.create_session(team)
    first = await runtime.respond(session.session_id, "第一条消息")
    second = await runtime.respond(session.session_id, "结合刚才的回答继续")
```

### 执行语义及定义决策

- 定义版本、原始字段及默认值未变。每会话经 Factory 创建独立 Registry，从团队 entry_agent 开始调用。
  可以复用相同模型和 Factory 服务，但不会共享角色实例、当前任务或历史容器。
- 合法入口 reply 保存 completed TurnResult；自然语言是否包含“完成”不影响状态。
  合法 delegate 返回 failed，`error_code="delegation_not_implemented"`，回复为空，不调用协作者。
- 已开始轮次的模型、动作格式、权限、超时及字符超限等运行失败返回 failed 和固定错误说明，
  不把原始错误、部分回答或委托正文存成普通助手回复。取消先记录 cancelled，再传播 CancelledError。
  输入或会话在轮次开始前无效时直接抛出异常，不伪造已运行的轮次。
- `history=user_visible` 只读取同会话 completed 轮次，形成完整用户/最终助手问答对。
  `none` 不读取旧历史，ContextBuilder 也忽略显式传入的 history。
  失败、取消及未完成委托不会进入下一轮成功历史；诊断轮次记录仍保留。
- 裁剪只移除最早完整轮次，保留连续最新后缀。当前任务、明确消息、角色 Prompt、必要协议、
  接收方目录和预算不可裁剪；这些部分单独超限，在模型请求前失败。
- `max_chars` 明确定义为三个逻辑字符串的 Python len 之和：完整系统指令、规范载荷 JSON、
  本次响应 Schema 规范 JSON（计一次）。JSON 使用 ensure_ascii=False、排序键、紧凑分隔符及 allow_nan=False。
  计入键名、标点和转义字符；不计供应商 HTTP 包装、头部、凭据或适配器额外说明。
  这是逻辑字符预检，不是 UTF-8 字节、精确 token 数或供应商上下文窗口计量。
- 同一会话第二个活跃请求立即抛出 SessionBusyError，不新增轮次或模型请求。不同会话可并发。
  ID、UTC wall clock、monotonic clock、Factory、存储和模型均可注入；剩余期限覆盖等待历史和模型调用，
  返回后再次检查截止时间。未来外部存储后端需落实其事务 I/O 期限和取消原子性。
- Runtime / Registry 关闭阻止新操作，取消并等待本次操作完成，释放自有资源而保留共享客户端。
  重复关闭不重复释放；运行记录仍可从存储读取。内存默认实现没有引入任何文件、SQL 或后台服务。

### 实际验证结果

测试及示例均设置 `LANGFUSE_TRACING_ENABLED=false`，供应商传输使用 MockTransport，无在线模型请求。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -I -m unittest discover -s tests -p test_conversation_context.py -v` | **9 项通过，0.004 秒** |
| `.venv/bin/python -I -m unittest discover -s tests -p test_conversation_runtime.py -v` | **28 项通过，0.146 秒** |
| `.venv/bin/python -I -m unittest discover -s tests -q` | **310 项通过，2.419 秒**，包含原有全部 273 项及最初 169 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0，旧工具及双审核流程保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0，2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份定义 Schema 与类型精确一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，`No broken requirements found.` |
| `ast.parse(..., feature_version=(3, 10))` | 全部 conversation 源码和新增测试通过 Python 3.10 语法检查 |
| `git diff --check` | 通过 |
| 原文件 SHA-256 / 原测试 ID 集合核对 | 原测试、Schema、旧核心及前序加载/编译/Factory/Registry 保留，未删减覆盖 |

新增覆盖：两轮历史、none/user_visible、精确字符边界、完整历史裁剪、超大当前请求、
完整不可裁剪消息和权限目录、状态不依据自然语言、空/坏响应无正常回复、未实现委托明确失败、
取消及后续重试隔离、同会话忙状态、不同会话共享模型并发隔离、时钟/ID 注入、超时和历史读取期限、
输入数据与系统指令隔离、存储状态一致性和原子活跃轮次、资源回滚/幂等关闭及上下文关闭循环等待，
以及 Gemini / DeepSeek 实际适配代码的两轮请求编码和历史传递。

实际日志在 `.verification/step04-*.log`，机器可读结果见
[step04-final-verification.json](../.verification/step04-final-verification.json)。
验证环境仍为 Python 3.13.1、Pydantic 2.14.3，依赖及发行版本未改。

**未运行：** 真实模型在线评测、Python 3.10 实际解释器运行、最终 wheel 构建及源码外安装验收。
未把 MockTransport 当作真实模型质量或真实服务器 Schema 接受验证；最终安装验收仍留至第 10 步。

### 第 05 步衔接

- 当前 Runtime 只执行入口一次调用，合法 delegate 明确返回未实现错误。后续可在这个分支实现确定性调度，
  不能直接把协作者正文当作入口最终回复，也不能把每次调用传入的预算值当成已经实现的共享计数器。
- ContextBuilder 已统一执行角色历史策略和字符预算，后续协作者也必须沿用它；显式消息仍保持数据身份。
- 后续分发必须再次校验注册、允许边、深度、调用栈及共享额度/期限，并保留取消与会话隔离保证。
- SessionStore 当前只提供内存执行与明确接口。SQLite、保存/恢复、遗留 running 状态识别、完整快照恢复
  和哈希完整性验证留给第 06 步；Runtime 目前只使用它自己创建并初始化的会话。
- 没有实施多 Agent 委托调度、CLI、数据库、后台任务或领域业务模块。本阶段未提交或推送。

等待用户发送下一阶段。

## 2026-11-18 · 第 05 步：多 Agent 委托调度与共享预算

**状态：已完成并通过本阶段验收。仅实施第 05 步，未开始第 06 步。**

### 前序核对和实际变更

- 已读取通用要求、第 01 步契约、第 05 步说明、实施计划、依赖和历史状态，核对前四步实际接口。
  未发现适用的 `AGENTS.md`；保留之前未提交的工作区内容，Git HEAD 仍为
  `aae64e7151509582c1cfb4067562d8e779603ab8`。本阶段未提交或推送。
- 改动前完整离线回归 **310 项通过，2.074 秒**。原 84 个文件的 SHA-256、原测试 ID 和执行结果见
  [step05-baseline.json](../.verification/step05-baseline.json) 与
  [step05-baseline-tests.log](../.verification/step05-baseline-tests.log)。
- `conversation/runtime.py`：将第 04 步的临时未实现分支替换为串行显式调用栈；
  每次分派重新校验注册和允许边，支持嵌套委托、直接调用者返回、父帧继续及入口最终回复。
  所有调用共享整轮额度和单一截止时间，失败或取消时关闭记录并清空临时栈。
- `conversation/agent.py`：新增兼容的 before_model_call 同步钩子，使额度扣减与期限复查紧邻真实客户端调用。
- `conversation/messages.py`：增加冻结的 DelegationResult、AgentCall、ConversationMessage，
  AgentCallInput 增加默认空的 delegation_results；原模型动作字段及响应 Schema 保持不变。
- `conversation/context.py`：按当前帧传入明确的咨询问题/回复，校验结果接收者及来源权限，
  将这些必需结果纳入字符预算，不静默裁剪或广播。
- `conversation/sessions.py`：TurnResult 增加 model_calls；Turn 增加调用/消息元组，校验计数、
  帧身份、祖先、直接回复及消息与动作的一致性；正常 result() 排除诊断 trace。
- 增加预算、深度和活动循环错误并公开导出；原始定义、定义 Schema、旧 AgentPair / ReAct / 工具、
  供应商、Factory / Registry 及依赖文件未改。
- 新增 `tests/test_conversation_delegation.py` 的 29 项测试，并更新一项临时阶段测试，说明见下文。
  新增 [DELEGATION.md](DELEGATION.md)，同步更新 README、定义、Agent 及 Runtime 使用说明。

### 接口及类型扩展

会话主入口保持不变：

```python
await ConversationRuntime.respond(
    session_id: str, message: str, *, messages: tuple[CollaborationMessage, ...] = (),
) -> TurnResult

await AgentRunner.run(
    request: AgentCallInput, *, before_model_call: Callable[[], None] | None = None,
) -> AgentAction

DelegationResult(*, sender: RoleId, recipient: RoleId, request: NonBlankText, content: NonBlankText)
# AgentCallInput 新增：delegation_results: tuple[DelegationResult, ...] = ()
# TurnResult 新增：model_calls: int = 0
# Turn 新增：calls: tuple[AgentCall, ...] = ()；messages: tuple[ConversationMessage, ...] = ()
```

新增诊断类型及错误均可从 `agent_harness.conversation` 导入：

```python
AgentCall(*,
    session_id: NonBlankText, turn_id: NonBlankText, frame_id: NonBlankText, call_id: NonBlankText,
    parent_call_id: NonBlankText | None = None, previous_call_id: NonBlankText | None = None,
    sender: RoleId | None = None, agent_id: RoleId, depth: int,
    status: Literal["running", "completed", "failed", "cancelled"], started_at: AwareDatetime,
    finished_at: AwareDatetime | None = None, model_called: bool = False,
    action: AgentAction | None = None, error_code: NonBlankText | None = None,
)
ConversationMessage(*,
    message_id: NonBlankText, session_id: NonBlankText, turn_id: NonBlankText, call_id: NonBlankText,
    parent_call_id: NonBlankText | None = None, sender: RoleId | None, recipient: RoleId | None,
    kind: Literal["request", "delegate", "reply"], content: NonBlankText, created_at: AwareDatetime,
)
ModelCallBudgetExceeded()
DelegationDepthExceeded()
DelegationCycleError()
```

三个新异常继承 ActionPermissionError / 原有 AIProviderError，说明固定，不包含原始输出或凭据。
SessionStore 方法签名没有改变；本阶段 trace 随终态一次性写入内存，不声称已经过程持久化。

使用方法仍是先用 RuntimeServices / Factory 创建会话，再调用 respond()。
普通返回只输出入口最终 reply、安全错误及调用次数；显式诊断通过
`turn = await runtime.store.get_turn(result.turn_id)` 后读取 `turn.calls` / `turn.messages`。
完整示例和计数、身份规则见 [DELEGATION.md](DELEGATION.md)。

### 路由、预算及数据边界

- 定义版本、字段、默认值不变，模式仍只有 delegation。运行代码不判断固定角色名称，也不按名称触发审核。
- 每次模型调用使用唯一 call_id；逻辑帧使用稳定 frame_id。parent_call_id 指向创建子帧的 delegate 调用，
  previous_call_id 指向同一帧的前次模型调用。例如 A1→B1→C1→B2→A2，B2.parent=A1，B2.previous=B1。
- 模型不提供 sender、call_id 或父关系；额外动作字段被拒绝，正文中伪造的元数据只作为数据。
  消息 ID、会话/轮次、发送者、接收者、时间和调用关系均由框架生成；用户端点用 None 表示，不占用任何角色名。
- 协作者仅得到当前委托任务、调用者明确发来的请求、它自身策略允许的成功用户历史，及本帧自己的咨询结果。
  不广播父角色全部输入、兄弟结果、孙角色原文或其他角色 Prompt；返回只到直接调用者。
  只有入口 reply 完成整轮并进入成功用户历史，正常 TurnResult 不包含子角色诊断文本。
- 每轮共用一个额度计数器与绝对截止时间；委托、返回、父帧继续、重复咨询均不重置。
  在上下文预检之后、即将进入 LLMClient.generate 时扣减，计入成功或失败的客户端调用尝试，
  不代表供应商确认的计费请求。未进入 generate 的预检或分派失败不扣额度。
- 入口深度为 0，委托加 1；最大深度处可以 reply，父帧恢复回到父深度。
  在下一次模型请求前、上下文准备后及分派时复查期限/额度/深度，余额为零不发额外请求。
- 循环图和自边仍可声明；向当前活动栈已有角色委托会以 delegation_cycle 失败。
  已结束子帧可以再次咨询，反复咨询由共享额度约束。多限制同时触发时报告首先检查到的错误。
- 原有安全错误分类保留，增加 model_call_budget_exceeded、delegation_depth_exceeded、delegation_cycle。
  非法目标、耗尽、子调用失败等直接结束整轮，reply=None，不超额重试或调用入口“抢救”。
- 取消入口会取消当前唯一活跃模型请求，记录 cancelled、清空临时栈并向上传播取消；
  后续轮次使用新额度/期限/栈，失败或取消内容不进入正常成功历史。
- 单轮内部严格串行；并发会话可共享底层模型客户端，但调用帧、计数器、消息、历史缓存及结果完全隔离。
  字符计数仍沿用第 04 步逻辑输入定义，新增的当前帧结果计入必需载荷，不能当旧历史裁剪。

### 过渡测试的必要更新

原 `RuntimeTests.test_delegate_is_explicitly_unsupported_and_never_becomes_reply_or_calls_peer`
只描述第 04 步临时能力边界，与本阶段实现委托目标冲突，已替换为
`RuntimeTests.test_delegate_child_failure_never_becomes_final_reply_or_success_history`。
新测试保留“未完成内容不成为用户回复/成功历史”的断言，并加强为实际发起子调用后失败、
精确两次模型调用、不再请求入口救援，后续轮次历史仍无失败内容。
其余 309 个既有测试 ID 保留，最初 169 项及旧核心行为断言未改；没有删除覆盖来凑测试数量。

### 实际验证

测试和示例均设置 `LANGFUSE_TRACING_ENABLED=false`。原有供应商真实适配代码经 MockTransport
完成委托、子回复、入口继续的三次请求，未执行在线请求。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -I -m unittest discover -s tests -p test_conversation_delegation.py -v` | **29 项通过，0.200 秒** |
| `.venv/bin/python -I -m unittest discover -s tests -p test_conversation_runtime.py -q` | **28 项通过，0.143 秒**，包含升级后的过渡测试 |
| `.venv/bin/python -I -m unittest discover -s tests -q` | **339 项通过，2.369 秒**；新增 29 项，替换 1 项临时测试 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0，旧工具及双审核流程保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0，2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份定义 Schema 与类型精确一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，`No broken requirements found.` |
| `ast.parse(..., feature_version=(3, 10))` | 全部 conversation 源码、新增及本阶段调整测试通过 3.10 语法检查 |
| `git diff --check` | 通过 |
| 原文件 SHA-256 / 测试 ID 核对 | 旧核心、Schema、示例、依赖及其他既有测试未改；仅迁移上述临时测试 |

新增覆盖包括：任意角色 ID 的五次咨询流程、嵌套和直接返回关系、帧/调用 ID 与模型真实接口计数、
父帧继续和重复咨询、零余额/最后额度/深度边界、活动循环/自循环、未知/禁止目标、
绕过解析器时 Runtime 仍检查权限、模型返回后目标关闭仍拒绝分派、各角色上下文和消息可见范围、
正文伪造身份无效、子失败无救援、预检不扣次数、必需结果超限、单一截止时间及准备后复查、
真实异步超时/取消、清空栈后新轮次、关闭资源、共享客户端并发会话隔离、诊断不可变及序列化一致性，
以及两种现有供应商的委托传输衔接。

实际日志为 `.verification/step05-*.log`，完整命令、测试 ID 迁移与机器结果见
[step05-final-verification.json](../.verification/step05-final-verification.json)。
环境仍为 Python 3.13.1、Pydantic 2.14.3；依赖和发行版本未改。

**未运行：** 真实模型在线评测、Python 3.10 实际解释器运行、最终 wheel 构建及源码外安装验收。
未将模拟传输称为真实模型协作质量或真实服务器 Schema 接受验证；最终安装验收仍留至第 10 步。

### 第 06 步衔接

- 当前内存 Turn 已携带完整 calls / messages 与精确 model_calls，可为 SQLite 的通用调用及消息表提供数据边界。
  正常 TurnResult 排除 trace，存储与恢复应保留这一区分。
- 本阶段只在终态将诊断一次性写入内存，尚未实现调用过程逐步落盘、SQLite、恢复、遗留 running 识别或自动重放。
  后续持久化必须定义事务、取消原子性、快照来源完整性及恢复校验，不能把本阶段内存 trace 当作已经持久化。
- 恢复新 Registry 时复用 Factory；模型服务与凭据仍由宿主独立注入，不从快照反序列化活跃客户端。
  保留当前帧/直接调用者语义、全局预算、失败不发布子回复、会话隔离和关闭契约。
- 未开始 CLI、数据库、后台调度、领域业务模块或后续评测阶段。本阶段未提交或推送。

等待用户发送下一阶段。

## 2026-11-19 · 第 06 步：SQLite 会话存储与快照恢复

**状态：已完成并通过本阶段验收。仅实施第 06 步，未开始第 07 步。**

### 前序核对与实际变更

- 已完整读取通用要求、第 01 步说明、第 06 步说明、实施计划、依赖及前序状态，核对第 05 步
  SessionStore、Turn、调用/消息 trace、Factory 和 Runtime 的实际接口。未发现适用的 AGENTS.md。
- 开始时已有前五步未提交改动，全部保留；Git HEAD 仍为
  `aae64e7151509582c1cfb4067562d8e779603ab8`。本阶段没有提交或推送。
- 改动前完整离线回归 **339 项通过，3.394 秒**。原 88 个文件 SHA-256、339 个测试 ID 和 Git HEAD
  见 [step06-baseline.json](../.verification/step06-baseline.json)；实际输出见 step06-baseline-tests.log。
- 新增 `conversation/sqlite_store.py`：用户指定数据路径、迁移版本、七张通用表、事务提交、遗留 running
  恢复、连接/文件锁生命周期、一致性读取和会话导出。
- 新增 `conversation/snapshots.py`：严格冻结的 DefinitionSnapshot、SessionEvent、SessionExport，
  安全的存储 JSON 解析、版本及完整内容哈希/协作图校验。
- 扩展 `conversation/runtime.py`：显式 restore_session，经 Factory 重建 Registry；恢复资源回滚、
  并发/关闭取消保护；最终写入失败使用 storage_error，不返回成功或保留面向用户的最终 reply 消息。
- 扩展 `conversation/sessions.py`：TurnStatus 增加 interrupted；Protocol 和内存实现增加 reopen_session、
  list_sessions。原方法签名、默认内存运行方式及旧会话关闭行为保持兼容。
- 更新 conversation 公开导出；新增 `tests/test_conversation_persistence.py` 的 **33 项测试**及
  [SESSION_PERSISTENCE.md](SESSION_PERSISTENCE.md)，同步更新 README 和 Runtime 文档。
- 未修改原始定义类型、两份 Schema、依赖、发行版本、旧核心、既有测试或示例。
  本阶段已有文件的修改仅为上述三个 conversation 文件、README、Runtime 文档及本状态文件。

### 已实现接口

以下入口均可从 `agent_harness.conversation` 导入；SQLite 后端实现原 SessionStore 接口：

```python
SQLiteSessionStore(path: str | Path)
SQLiteSessionStore.schema_version == 1

await store.create_session(session: Session) -> None
await store.get_session(session_id: str) -> Session
await store.close_session(session_id: str) -> None
await store.reopen_session(session_id: str) -> Session
await store.list_sessions() -> tuple[Session, ...]
await store.begin_turn(turn: Turn) -> None
await store.finish_turn(turn: Turn) -> None
await store.get_turn(turn_id: str) -> Turn
await store.list_turns(session_id: str) -> tuple[Turn, ...]
await store.export_session(session_id: str) -> SessionExport
await store.aclose() -> None

await ConversationRuntime.restore_session(session_id: str) -> Session

DefinitionSnapshot(*,
    snapshot_version: Literal["1"] = "1", definition_version: Literal["1"] = "1",
    runtime_version: NonBlankText, team: ResolvedTeamSpec,
)
DefinitionSnapshot.capture(team: ResolvedTeamSpec) -> DefinitionSnapshot
SessionEvent(*,
    event_id: int, session_id: NonBlankText, turn_id: NonBlankText | None = None,
    kind: Literal["session_created", "session_reopened", "session_closed", "turn_started",
                  "turn_completed", "turn_failed", "turn_cancelled", "turn_interrupted"],
    created_at: AwareDatetime,
)
SessionExport(*,
    export_version: Literal["1"] = "1", session_id: NonBlankText, created_at: AwareDatetime,
    closed: bool, snapshot: DefinitionSnapshot, turns: tuple[Turn, ...], events: tuple[SessionEvent, ...],
)
TurnStatus = Literal["running", "completed", "failed", "cancelled", "interrupted"]
```

使用方式：将 `SQLiteSessionStore("/path/to/conversations.sqlite3")` 注入 Runtime 的 store 参数，
正常 create_session / respond；退出后新建 store 和 Runtime，重新注入模型服务，调用
`await runtime.restore_session(saved_id)`，再 respond。关闭顺序为 Runtime、store、宿主共享客户端。
两者均支持 async with；Runtime 不代替宿主关闭 store。导出用
`(await store.export_session(saved_id)).model_dump_json(indent=2)`，完整示例见上述持久化文档。

### 事务、恢复及定义边界

- SQLite 迁移版本为 PRAGMA user_version=1；空数据库在一个事务中创建 sessions、definition_snapshots、
  agent_specs、turns、agent_calls、messages、events 和必要索引/外键。重复初始化不重建，
  迁移失败回滚 DDL/版本号；未知版本和已有未版本化数据库拒绝且不覆盖。
- 创建会话时完整解析定义、Prompt、角色及会话行一起提交；本机来源路径不持久化。
  仅保存模型档案名称，不保存环境变量、客户端、凭据或底层异常详情。
- 快照分别记录容器版本 1、定义版本 1、所有 Team/Agent 的 schema_version 以及实际安装发行版 0.1.0。
  恢复重新计算每个 Agent/Team 哈希，核对角色唯一性、入口、接收方、排序和独立角色表。
  未知版本、结构、重复 JSON 键、未知字段或完整性错误都拒绝，不重读外部文件进行替换。
- restore_session 仅用已存快照，通过同一 Factory 创建新实例，保持 session_id、agent_id、历史和定义哈希，
  instance_id 重新生成。模型档案必须由宿主重新提供，初始化失败清理部分资源且不重新打开会话。
  同一 Runtime 重复初始化或并发恢复同一会话被拒绝；Runtime 关闭能取消正在恢复的 Factory。
- 模型调用前提交原始用户输入及 running 开始记录；模型等待期间不持有数据库事务。
  终态的 calls / messages、最终 reply、completed 状态和事件在同一事务保存。
  提交失败不会留下半个完成轮次；Runtime 尝试保存 storage_error，若仍不可写则抛错并保留 running 供恢复。
- 失败/取消时 reply=None，不保留面向用户的最终 reply 消息，不向用户发布协作者中间结果。
  取消先保存终态再传播 CancelledError；成功历史只读取 completed，none 策略在恢复后继续执行。
- 启动在排他文件锁保护下识别 running，对其快照先进行版本和完整性检查，然后原子标记 interrupted，
  保存固定错误/结束时间/事件。未知定义版本不会被当前恢复规则修改。已有终态不重复处理，不自动重放请求。
- 调用/协作 trace 在终态整体提交，没有实现模型调用期间的逐调用检查点。
  进程崩溃时未提交的 trace、输出和次数不可恢复；interrupted 中的 model_calls 只代表已知持久化次数
  （当前起始记录为 0），不能据此宣称没有真实请求或费用。此边界已在使用文档明确说明。
- sqlite3 连接只在创建线程使用；所有方法内部是短小、不让出的同步事务，锁等待为 0，
  外部写锁立即失败。数据文件旁持有进程级 .lock 文件锁，禁止第二个 store 误中断活跃服务；
  一个 store 可承载多个隔离会话。关闭幂等且不删除锁文件。慢磁盘仍可能阻塞所在事件循环。
- SessionExport 是明确的严格冻结数据结构，在一致读事务中包含定义、会话、轮次与诊断；不包含注入服务或凭据。
  Prompt 和对话正文按用户提供的文本保存，没有新增通用正文脱敏、加密或导入/重放接口。
  events 仅保存本存储最小生命周期元数据，第 08 步的事件回调/追踪系统没有提前实施。

### 实际验证结果

全部模型测试和旧示例设置 `LANGFUSE_TRACING_ENABLED=false`，持久化测试使用临时目录、确定性客户端，
没有模型网络请求或密钥要求。以下命令均实际执行；测试额外启用 ResourceWarning 错误检查：

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_conversation_persistence.py -v` | **33 项通过，0.665 秒** |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q` | **372 项通过，3.061 秒**，原有 339 个测试 ID 全部保留，新增 33 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0；旧工具及输入/输出审核顺序保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0；2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份 Schema 与定义类型一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，No broken requirements found. |
| `ast.parse(..., feature_version=(3, 10))` | 全部 16 个 conversation 源码文件和本阶段新增测试通过 3.10 语法检查 |
| `git diff --check` | 通过 |
| 原文件 SHA-256 / 原测试 ID 核对 | 原 339 项测试未删减或改写；Schema、依赖、旧核心、示例和前序独立模块未改 |

测试覆盖：正常保存、关闭和恢复、稳定角色/新实例身份、两轮成功历史；修改/删除外部文件后的快照一致性；
委托调用和直接返回 trace 恢复；失败/取消不重放且无最终回复；共享客户端并发会话隔离及单会话忙状态；
模型等待时可从另一连接确认 running 已提交且无写锁；真实独立进程正常保存退出；
真实独立进程在已开始模型调用中 os._exit(23) 后仅中断一次、没有重放或重复回复；
completed 事务故障回滚、Runtime 失败提交、持续不可写后的恢复；创建事务及 DDL 迁移故障回滚；
未知数据库/快照/定义版本及启动拒绝旧 running 规则；快照篡改、重复 JSON 字段、哈希和协作图校验；
缺失模型档案、部分 Factory 初始化清理、并发恢复和关闭取消；文件排他、线程限制和幂等关闭；
导出结构往返、独立副本及注入凭据/本机路径不进入数据库或导出。

实际环境：Python 3.13.1、Pydantic 2.14.3、SQLite 3.45.3（macOS）。
实际命令、结果、测试 ID 和语法检查文件清单见
[step06-final-verification.json](../.verification/step06-final-verification.json)，日志为 `.verification/step06-*.log`。

**未运行：** 真实模型在线评测、Python 3.10 实际解释器运行、Windows 文件锁分支运行、
最终 wheel 构建及源码外安装验收（仍留至第 10 步）。语法检查不替代其他解释器或平台的实际运行验证。

### 第 07 步衔接

- CLI 可直接使用 create_session / restore_session / respond、list_sessions、get_turn 和 export_session；
  显式传入数据库路径，先关闭 Runtime 再关闭 store。不同进程同时管理同一数据文件会明确拒绝。
- 恢复只需要保存的 session_id、数据文件及重新注入的模型档案，不依赖源码树、原定义目录或 API Key 快照。
  不要将 restore_session 当作自动重试；interrupted 的后续输入是新轮次。
- 普通输出使用 TurnResult，诊断和导出才显式读取 calls / messages；未完成状态不进入成功用户历史。
- 没有新增 CLI、健康业务表、后台调度、事件总线或在线评测功能。本阶段未提交或推送。

等待用户发送下一阶段。

## 2026-11-19 · 第 07 步：CLI 交互和单次调用

**状态：已完成并通过本阶段验收。仅实施第 07 步，未开始第 08 步。**

### 前序核对与实际变更

- 已读取通用要求、第 01 步说明、第 07 步说明、实施计划、pyproject.toml 及前序状态，
  核对实际 Loader / Compiler、模型供应商、Runtime、Factory 和 SQLite 恢复/导出接口。
  未发现适用的 AGENTS.md，CLI 在开始时尚不存在。
- 改动前完整离线回归 **372 项通过，2.949 秒**。原 92 个文件的 SHA-256、原测试 ID、
  安装版本及 Git HEAD 见 [step07-baseline.json](../.verification/step07-baseline.json)。
  保留之前阶段的未提交改动，Git HEAD 仍为 `aae64e7151509582c1cfb4067562d8e779603ab8`；未提交或推送。
- pyproject.toml 增加唯一 console script：`agent-harness = "agent_harness.cli.commands:main"`。
  发行版本仍为 0.1.0，Python 仍为 3.10+，运行依赖未改。
- 新增 `agent_harness/cli/__init__.py`、`__main__.py`、`commands.py`、`services.py`、`chat.py`、
  `rendering.py`：argparse 命令、环境模型档案映射、受控输入及 SIGINT、输出和稳定错误适配。
  实际对话统一调用前六步服务，没有复制调度器、上下文逻辑或持久化实现。
- 新增 `tests/test_cli.py` 的 **35 项测试**，包括临时目录中的受控 stdin、已安装命令的子进程、
  真实 SIGINT、两种现有供应商的 MockTransport 请求及失败/资源边界。
- 新增 [CLI.md](CLI.md)，README 增加命令使用入口；本状态记录按阶段追加，保留全部历史。
  没有修改任何既有 conversation 模块、旧核心、Schema、旧测试或示例。

### 已实现命令与接口

注册命令与模块入口等价；下列全部已经接入真实服务：

```text
agent-harness validate --definition <team.json>
agent-harness inspect --definition <team.json>
agent-harness doctor --definition <team.json>
agent-harness run --definition <team.json> --message <text> [--json]
agent-harness chat --definition <team.json>
agent-harness chat --session <session_id>
agent-harness sessions list
agent-harness sessions export <session_id>
agent-harness runs show <turn_id>
python -m agent_harness.cli <same arguments>
```

统一 --data-dir 可位于总命令前、分组后或叶子命令后；默认 `~/.local/share/agent-harness`，
数据库名 `conversations.sqlite3`。普通元数据检查、空 sessions list、缺失记录的读取不创建数据库。
恢复、持久化、排他文件锁和 interrupted 识别沿用第 06 步接口。

CLI 的嵌入/离线测试入口位于 `agent_harness.cli.commands`：

```python
build_parser(*, stdout=None, stderr=None) -> argparse.ArgumentParser
main(argv=None, *, stdin=None, stdout=None, stderr=None,
     runtime_services: RuntimeServices | None = None) -> int
await async_main(argv=None, *, stdin=None, stdout=None, stderr=None,
                 runtime_services: RuntimeServices | None = None) -> int
```

同步进程入口使用 main，已有事件循环使用 async_main。runtime_services 只有调用者显式传入时才生效，
不能与 --profile 混用。共享注入客户端仍由宿主负责关闭；角色自有资源由 Runtime / Factory 释放。
库的原有公开导入不加载 CLI，也不依赖 CLI 初始化。

### 模型档案与输出契约

- 默认模型档案名为 default，供应商沿用 LLM_PROVIDER（空/省略为 gemini）；Gemini 和 DeepSeek
  分别使用既有 GEMINI_API_KEY / GEMINI_MODEL、DEEPSEEK_API_KEY / DEEPSEEK_MODEL 设置。
- 可重复 `--profile NAME=gemini` / `--profile NAME=deepseek` 显式声明其他档案名，
  也可覆盖 default 的供应商。相同供应商的别名共享一个现有客户端及连接池。
  这是 CLI 的宿主映射，不新增 AgentSpec / TeamSpec 字段、Schema、模型供应商或秘密配置文件。
- validate / inspect 只用已声明的档案名做引用校验，不要求密钥或创建 HTTP/数据库客户端。
  doctor 只用现有 Settings 检查凭据/模型配置是否存在及有效，并检查本地目录可写性，
  输出布尔结果和必要环境变量名称，不输出值、不认证远端、不发模型请求。
- 真实运行在创建会话前检查必需档案，缺少密钥、无效模型或供应商明确退出，绝不自动模拟。
  恢复只从数据库快照重建定义，需要重新提供模型映射/服务；不读取原定义或自动重放。
- run/chat 正常 stdout 只输出入口最终回复；进度、会话/轮次 ID、提示符和错误去 stderr。
  普通路径不打印动作 JSON、协作者中间正文、未完成草稿或私有推理。
- --json 输出单个完整 envelope：`output_version="1"`、ok、command，以及 result 或 error。
  error 有稳定 code/message，可带安全 details；失败 run 带安全 TurnResult，doctor 未就绪带检查结果。
  参数解析失败的 command 可为 null。未知参数值和底层异常文本不会直接回显。
- sessions export / runs show 是显式诊断，成功及解析后的运行错误默认都是 JSON envelope。
  导出保留通用 Prompt、对话和 trace，但不包含注入的凭据或活跃客户端。
  chat 拒绝 --json，避免连续交互破坏单对象契约；--help / --version 保留纯文本。

退出码已实现并测试：0 正常；2 参数；3 定义；4 模型配置/Agent 初始化或 doctor 未就绪；
5 轮次、存储、输入输出、清理及其他运行错误；130 整个命令取消。
交互单轮失败/取消会继续读取，用户随后 /exit 或 EOF 正常结束仍为 0，不隐瞒每轮记录的真实状态。

### 交互行为和资源边界

- 支持 /help、/agents、/history、/status、/new、/exit。/history 仅显示 completed 的用户/最终助手对，
  /status 显示会话 ID、轮次数、最近状态和调用次数；诊断命令不发模型请求。
- 多条普通输入复用同一会话、Registry 和角色实例。/new 明确创建新会话、新实例和空历史，
  成功后关闭旧会话但保留旧记录；由 --definition 启动时重新加载文件，由 --session 启动时沿用快照。
  /new 的定义/必需配置检查失败，旧会话仍可继续。
- Ctrl-C 在活跃模型调用时取消子 respond，等待保存 cancelled 后继续读取下一条输入；
  闲置输入时只取消输入等待，不新增轮次。失败/取消不污染下一轮成功历史。
  单次 run 的真实 SIGINT 保存 cancelled 并返回单个 JSON 错误和退出码 130。
- 标准输入由一个按需读取的 daemon 线程处理；Runtime、SQLite、模型与资源状态仍在事件循环线程。
  阻塞 stdin 不阻止整个命令取消或进程结束；正常退出关闭输入线程、恢复原 SIGINT 处理器。
  初始进度输出失败也会恢复信号处理并清理会话。实现没有使用 Python 3.11 专属取消接口。
- EOF / /exit 关闭 Runtime 后再关闭模型客户端和存储；不删除持久化记录。
  同一数据文件的另一个活跃 store 会明确失败，不绕过第 06 步文件锁，也不错误中断活跃轮次。

### 安装环境的实际问题与处理

首次执行 `.venv/bin/python -m pip install --no-cache-dir --no-deps --no-build-isolation -e .` 失败，
退出 2，原始错误为 `ModuleNotFoundError: No module named 'setuptools'` / BackendUnavailable。
完整日志保留在 [step07-install-first-attempt.log](../.verification/step07-install-first-attempt.log)，没有记为成功。

从已有本机 pip 缓存中找到所需 wheel，复制到被忽略的 `.tmp/step07-build-deps/`，
实际离线安装 setuptools 75.6.0 和 wheel 0.45.1，再重新注册 editable 入口：

```sh
.venv/bin/python -m pip install --no-index --no-deps --no-cache-dir .tmp/step07-build-deps/setuptools-75.6.0-py3-none-any.whl .tmp/step07-build-deps/wheel-0.45.1-py3-none-any.whl
.venv/bin/python -m pip install --no-index --no-cache-dir --no-deps --no-build-isolation -e .
```

两条均退出 0。仅补齐当前开发环境的构建工具，未修改项目运行依赖，没有请求网络包索引。
最终 `.venv/bin/agent-harness`、模块入口和安装元数据已实际验证，不把仅声明脚本当作已经安装。
日志为 step07-build-dependencies.log 和 step07-install.log；本次 editable 重装不是第 10 步发行 wheel 验收。

### 实际验证结果

测试和旧示例设置 `LANGFUSE_TRACING_ENABLED=false`，所有 CLI 数据使用临时目录。
真实供应商适配代码通过 MockTransport 执行，没有在线模型请求；测试显式注入客户端，没有自动模拟切换。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_cli.py -v` | **35 项通过，1.949 秒** |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q` | **407 项通过，4.855 秒**；原有 372 个测试 ID 全部保留，新增 35 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0；旧工具及输入/输出审核顺序保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0；2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份 Schema 与定义类型一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，No broken requirements found. |
| `.venv/bin/python -I -m agent_harness.cli --help` | 退出 0，显示实际已实现命令 |
| `.venv/bin/agent-harness --help` | 退出 0，已安装命令可用 |
| `.venv/bin/python -I -c 'import sys,agent_harness; assert not any(name == "agent_harness.cli" or name.startswith("agent_harness.cli.") for name in sys.modules)'` | 退出 0，原库导入不加载 CLI |
| `ast.parse(..., feature_version=(3, 10))` | 六个新 CLI 源码和新增测试共 7 个文件通过 3.10 语法检查 |
| `git diff --check` 及本阶段新文件空白检查 | 通过 |
| 原文件 SHA-256 / 测试 ID 核对 | 原有源码、测试、定义 Schema 和示例未改；已有文件只改 pyproject、README 和本状态文件 |

新增覆盖包括：无密钥校验/检查、有效定义和字段定位错误、未知档案与显式映射、参数错误与值不回显；
doctor 的两种供应商配置标志和无网络行为；run 文本/单 JSON、委托中间输出隔离、格式和供应商失败；
多轮历史和角色实例复用；全部斜杠命令、新会话和文件重载失败后的继续；删除原文件后的快照恢复；
SQLite 列表、导出、调用 trace 查询、缺失记录、损坏快照和文件锁；EOF、自有/共享资源所有权、
输入/进度失败、外部取消和阻塞 stdin；同供应商档案别名共享、跨供应商实际适配请求；
源码目录外的已安装 console / module 命令与受控输入子进程；真实 SIGINT 的活跃聊天、闲置输入和单次 run。

实际环境仍为 Python 3.13.1、Pydantic 2.14.3（macOS），发行版本 0.1.0。
完整命令、日志位置、实际测试 ID 和文件检查见
[step07-final-verification.json](../.verification/step07-final-verification.json)，原始输出为 `.verification/step07-*.log`。

**未运行：** 在线模型调用/质量评测、Python 3.10 实际解释器运行、Windows 终端/SIGINT 运行、
第 10 步发行 wheel 构建和源码外独立安装验收。MockTransport、语法检查和 editable 命令验证不替代这些验收。

### 第 08 步衔接

- CLI 的稳定 JSON envelope、退出码和 stdout/stderr 分流已实现，事件/追踪改造需保持这些契约。
  默认界面只显示入口最终回复；显式诊断命令才读取 trace，不应把模型动作或协作正文作为进度输出。
- CLI 只在适配层报告最小生命周期进度，没有提前新增 conversation 事件总线、Langfuse 过滤或内容采集规则。
  第 08 步应连接现有 Runtime/Factory 的真实事件边界，不再另起调度逻辑。
- 模型档案映射由 CLI 宿主注入，凭据及活跃客户端不写数据库或导出；保持快照版本、完整性和资源所有权。
- demo、两个场景定义包、模型评测留至第 09 步；发行打包验收仍留至第 10 步。本阶段未提交或推送。

等待用户发送下一阶段。

## 2026-11-19 · 第 07 步复验：CLI 交互和单次调用

**状态：第 07 步已完成，本次重新验收通过。未发现需修复的本阶段缺口，未进入第 08 步。**

### 实际变更与接口核对

- 重新读取 00-common.md、01-specs-and-baseline.md、07-cli.md、实施计划、pyproject.toml、
  当前阶段状态、CLI 源码和测试；未发现适用的 AGENTS.md。
  按“若本阶段已经完成，先验证，只修复真实缺口”执行，没有重复重写已实现能力。
- 本次只追加本条状态记录及 `.verification/step07-recheck-01-*` 复验基线、日志和结果。
  源码、测试、README、CLI 文档、定义 Schema、依赖及安装入口均未修改或重装，保留此前所有工作。
  没有提交、推送或实施后续阶段。
- 已安装 `agent-harness` 与 `python -m agent_harness.cli` 均可使用；已核对命令为
  validate、inspect、doctor、run、chat（定义启动/快照恢复）、sessions list/export、runs show。
  最小使用说明仍见 [CLI.md](CLI.md)，可从 `.venv/bin/agent-harness --help` 开始。
- 以下实际接口保持不变，位于 `agent_harness.cli.commands`：

```python
build_parser(*, stdout=None, stderr=None) -> argparse.ArgumentParser
main(argv=None, *, stdin=None, stdout=None, stderr=None,
     runtime_services: RuntimeServices | None = None) -> int
await async_main(argv=None, *, stdin=None, stdout=None, stderr=None,
                 runtime_services: RuntimeServices | None = None) -> int
```

- 定义字段与版本没有变化；CLI JSON 输出版本仍为 `output_version="1"`，退出码仍为
  0 正常、2 参数、3 定义、4 配置/初始化、5 运行、130 整个命令取消。
  --data-dir、显式 --profile 映射、正常输出/诊断分流和六个聊天命令保持原契约。

### 本次实际验证

以下命令均实际重新执行；模型测试使用显式注入客户端或 MockTransport，设置
`LANGFUSE_TRACING_ENABLED=false`，所有 CLI 会话数据均位于临时目录，无在线模型请求。

| 实际命令/检查 | 本次结果 |
| --- | --- |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_cli.py -v` | **35 项通过，2.173 秒** |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q` | **407 项通过，4.993 秒**，全部既有测试 ID 保留，没有新增、删除或改写测试 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0，旧工具及审核流程通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0，离线示例通过 |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份定义 Schema 与当前模型一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，No broken requirements found. |
| `.venv/bin/python -I -m agent_harness.cli --help` | 退出 0，模块入口可用 |
| `.venv/bin/agent-harness --help` | 退出 0，已安装命令可用 |
| `.venv/bin/python -I -c 'import sys,agent_harness; assert not any(name == "agent_harness.cli" or name.startswith("agent_harness.cli.") for name in sys.modules)'` | 退出 0，旧库导入不加载 CLI |
| `ast.parse(..., feature_version=(3, 10))` | 六个 CLI 源码和 CLI 测试共 7 个文件通过 Python 3.10 语法检查 |
| `git diff --check`、本轮前后文件 SHA-256 和原状态记录前缀核对 | 通过；只追加状态记录，既有内容保留 |

35 项 CLI 测试重新覆盖无密钥校验/检查、真实供应商适配传输、单 JSON 与最终回复分流、
受控 stdin、源码外子进程、多轮实例复用、快照恢复、会话/调用诊断、错误退出码和资源清理；
活跃聊天、闲置输入和单次 run 的真实 SIGINT 子进程用例均通过。

当前验证环境仍为 Python 3.13.1、Pydantic 2.14.3，安装包版本 0.1.0。
本次独立记录见 [step07-recheck-01-results.json](../.verification/step07-recheck-01-results.json)，
复验前文件与测试清单见 [step07-recheck-01-baseline.json](../.verification/step07-recheck-01-baseline.json)，
实际日志为 `.verification/step07-recheck-01-*.log`，没有覆盖上一轮结果。

**未运行：** 在线模型调用/质量评测、Python 3.10 实际解释器运行、Windows 终端/SIGINT 运行、
第 10 步发行 wheel 构建和源码外独立安装验收。

### 后续衔接

第 08 步尚未开始；现有 CLI 接口、输出版本、退出码、恢复和资源契约可直接供其继续使用。
本次没有增加事件总线、追踪改造、demo、场景定义包或评测入口。

等待用户发送下一阶段。

## 2026-11-19 · 第 08 步：事件、诊断与异常完善

**状态：已完成并通过本阶段验收。仅实施第 08 步，未开始第 09 步。**

### 前序核对与实际变更

- 已读取通用要求、第 01 步和第 08 步说明、实施计划、pyproject.toml、历史状态，
  核对当前 CLI、Runtime、Factory、SQLite、两种供应商及 Langfuse / OTel 的实际代码与测试。
  未发现适用的 AGENTS.md。开始时没有统一对话事件，现有 observation 会直接传入完整 payload。
- 改动前完整离线回归 **407 项通过，4.880 秒**。原 100 个文件 SHA-256、测试 ID、版本和 Git HEAD
  见 [step08-baseline.json](../.verification/step08-baseline.json)。保留此前全部未提交内容，
  HEAD 仍为 `aae64e7151509582c1cfb4067562d8e779603ab8`；本阶段未提交或推送。
- 新增 `conversation/events.py`：严格冻结的 ConversationEvent / TokenUsage、同步可选 EventEmitter、
  事件上下文与定义/角色元数据。统一接入编译、快照恢复、实例创建/释放及实际调度边界。
- 扩展 `conversation/compiler.py`、`factory.py`、`agent.py`、`runtime.py`：创建/释放事件、调用树身份、
  调用与轮次终止事件、对应模型执行 span、单次用量上下文，及存储确认后的完成报告。
- 扩展 `conversation/sessions.py`：TurnResult / Turn 增加可空 error_agent_id、error_call_id，
  校验定位与真实调用一致。成功结果仍不包含协作 trace；旧 JSON 缺失新字段时使用 None。
- 扩展 `observability.py`：默认元数据采集、独立内容开关、统一创建/更新/传播过滤、
  任务局部采集策略及用量通道；SDK 和日志失败不覆盖业务结果，移除可能包含敏感响应的异常堆栈日志。
- Gemini / DeepSeek 仅补充对实际响应 usage（含 usage-only 流帧）的读取，不改变请求、动作、
  LLMClient 返回类型或公开供应商入口。未重构原 DialogueAgent、ReviewAgent、AgentPair、ReAct 或工具执行。
- CLI 增加 --events 元数据 JSON 行（stderr），失败文本/JSON 增加角色与调用定位，保持原 stdout、
  单 JSON envelope、退出码和聊天取消契约。conversation 公开导出新事件类型。
- 新增 `tests/test_conversation_events.py` **21 项**和 `tests/test_observability_privacy.py` **12 项**。
  旧追踪测试只在 setUp 显式启用内容采集，全部原断言保留，详见下文。
- 新增 [EVENTS_AND_OBSERVABILITY.md](EVENTS_AND_OBSERVABILITY.md)，同步更新 README、定义加载、
  Runtime、CLI 和持久化说明。本状态文件追加记录，不覆盖历史。
  依赖、发行版本、AgentSpec / TeamSpec 字段、定义 Schema、数据库迁移版本均未改变。

### 已实现接口与契约

以下事件对象可从 `agent_harness.conversation` 导入：

```python
EventEmitter(consumers: Iterable[Callable[[ConversationEvent], None]] = (), *, trace: bool = True)
EventEmitter.emit(kind: EventKind, **fields) -> ConversationEvent | None
event_context(emitter: EventEmitter | None = None, **fields)  # context manager
TokenUsage(*, input_tokens: int | None = None, output_tokens: int | None = None,
           total_tokens: int | None = None)

ConversationEvent(*,
    event_version: Literal["1"] = "1", event_id: NonBlankText, kind: EventKind, created_at: AwareDatetime,
    definition_version: Literal["1"] = "1", definition_hash: ContentHash | None = None,
    team_id: RoleId | None = None, session_id: NonBlankText | None = None, turn_id: NonBlankText | None = None,
    agent_id: RoleId | None = None, instance_id: NonBlankText | None = None, call_id: NonBlankText | None = None,
    parent_call_id: NonBlankText | None = None, previous_call_id: NonBlankText | None = None,
    frame_id: NonBlankText | None = None, recipient: RoleId | None = None,
    model_profile: NonBlankText | None = None, prompt_hash: ContentHash | None = None,
    source: DefinitionSource | None = None, elapsed_seconds: float | None = None,
    status: Literal["loaded", "created", "disposed", "running", "completed", "failed", "cancelled"],
    error_code: ErrorCode | None = None, model_calls: int | None = None,
    model_called: bool | None = None, persisted: bool | None = None, usage: TokenUsage | None = None,
)
```

事件类型包括要求的 definition_loaded、agent_created、agent_disposed、turn_started、agent_started、
agent_delegated、agent_replied、turn_completed、turn_failed、turn_cancelled；另外增加
agent_failed / agent_cancelled，保证已开始调用的异常分支也有明确终止事件。
错误码为封闭的安全 Literal，计数非负、耗时非负且有限；事件禁止 Prompt、task、content、API Key、reasoning 等额外字段。

兼容新增的关键字参数及结果字段：

```python
SpecCompiler.compile(definition: LoadedTeamDefinition, *, model_profiles: Iterable[str],
                     events: EventEmitter | None = None) -> ResolvedTeamSpec
load_definition(team_path: str | Path, *, model_profiles: Iterable[str],
                events: EventEmitter | None = None) -> ResolvedTeamSpec
ConversationRuntime(..., events: EventEmitter | None = None)
# TurnResult / Turn 新增：
error_agent_id: RoleId | None = None
error_call_id: NonBlankText | None = None
```

原 Runtime create/restore/respond、Factory/Runner、SessionStore 方法签名及模型动作保持兼容。
CLI --events 可在总命令、分组或叶子命令位置使用，事件每行一个 JSON 写 stderr；
输出 envelope 仍为 output_version="1"、退出码仍为 0/2/3/4/5/130，结果内新增可空错误定位字段。

在 `agent_harness.observability` 提供：

```python
content_capture_enabled() -> bool
capture_content(enabled: bool)  # task-local context manager
filter_attributes(attributes: dict, *, capture: bool | None = None) -> dict
capture_model_usage()  # yields UsageCapture(usage: dict[str, int] | None)
record_model_usage(*, input_tokens=None, output_tokens=None, total_tokens=None)
```

最小用法：`events = EventEmitter([records.append])`，同时传给 load_definition / ConversationRuntime。
CLI 可用 `agent-harness run --definition <team.json> --message <text> --json --events --data-dir <directory>`。
完整示例和字段边界见上述新文档。

### 关联、隐私与持久化决策

- 定义编译成功后报告团队及各角色 definition_loaded；恢复快照校验通过后亦报告，source=None，
  不重读原文件、不伪造文件来源、不重放模型调用。prompt_hash 是实际 Prompt UTF-8 SHA-256，
  与含其他执行配置的 Agent/Team 定义哈希明确区分。
- 事件沿用实际 session/turn/agent/instance/call/frame 身份。parent_call_id 表示委托来源，
  previous_call_id 表示同帧继续，与 Turn.calls 一致。创建和释放使用真实实例 ID，幂等关闭只释放/报告一次。
- 事件和模型用量均使用 ContextVar，wait_for 子任务继承当前调用，而并发会话相互隔离；
  退出恢复原上下文，释放事件不会错误携带刚结束轮次的 ID。
- 新模型执行 span 层级为 conversation.turn → conversation.agent → 现有 Gemini/DeepSeek generation。
  串行调用 span 的物理父子关系与跨调用的逻辑委托关系分开，由稳定调用 ID 关联完整调用树。
  原审核、修订、工具 span 及 user/session/requestId 关联均保留。
- agent_started 表示调用记录/上下文准备已开始，不代表已经发模型请求；终止事件给出真实 model_called。
  权限、深度、预算及循环检查通过且建立子帧后才报告 agent_delegated；不会把非法目标当作实际协作。
- 入口/子角色 reply 事件只是调用返回。只有 store.finish_turn 成功后才报告 turn_completed。
  失败/取消也在对应状态写入成功后报告；必要写入仍失败时抛错并报告 turn_failed / storage_error、persisted=False，
  不冒充成功或可靠保存。persisted=True 表示所选 SessionStore 确认操作，内存实现仍不具备跨进程耐久性。
- 可选消费者或 SDK 的异常只产生固定警告，不记录原错误/敏感堆栈，不改变正常回复或吞掉真正业务异常。
  消费者必须同步、短小、不阻塞；其执行时间仍属于请求实际耗时，不能注册为必要存储写入的替代路径。
- 默认关闭 input/output 内容采集，元数据使用明确允许清单，source 和 usage 子对象也限制允许字段。
  Span 创建、update、传播共用一套过滤；模型名、有限生成设置、ID、状态和供应商实报计数可作为元数据。
  未开启正文采集时不上传完整 Prompt、任务、历史、协作结果或最终回复。
- 开启 Langfuse 与正文采集相互独立。只有 AGENT_HARNESS_CAPTURE_CONTENT=true/1/yes/on，
  或任务局部 capture_content(True) 显式选择正文。每个 span 在创建时固定决定，不受后续临时开启影响。
  即使正文开启，结构化凭据字段、已知环境凭据值、Bearer 等内容和标准私有推理字段仍过滤；
  现有供应商继续排除 thought / reasoning_content。过滤追踪副本，不改业务输入输出或审核逻辑。
- 实报 usage 从 Gemini usageMetadata、DeepSeek usage 读取，含流式 usage-only 帧。
  缺失/不合法字段保持 None；不接受布尔/负数/字符串计数，不相加推算 total、费用或以字符数估 token。
  单次调用只合并供应商实报字段，未知时整个 usage=None，多个角色不会共享计数器。
- 统一元数据事件是可选消费者/追踪通道，不自动持久化为 SQLite 全量事件表；现有 SQL events 仍是第 06 步
  最小存储生命周期记录。用户选用消费者或重定向 --events 可自行保留，不新增后台归档/重放任务。
- 显式 runs show / sessions export 继续提供用户已保留的协作内容；默认界面不展示中间正文或私有推理。
  新模式不因为角色名叫 reviewer 而增加门控或声称审核批准；旧 AgentPair 仍只交付批准内容。

### 旧追踪测试的兼容处理

`tests/test_agent_observability.py` 的 TraceTests.setUp 仅增加注释和
`AGENT_HARNESS_CAPTURE_CONTENT=true` 的显式测试环境设置，使原有完整/部分输出断言在明确选择内容后继续运行。
旧测试中的层级、调用关联、工具结果、修订、完整流、取消部分输出、错误和并发断言全部保留。
机器核对移除新增两行后的文件 SHA-256 与本阶段基线完全一致，原 12 个追踪测试 ID 未改。
另外新增独立默认元数据测试及真实 InMemorySpanExporter 检查，没有通过删除旧测试规避隐私要求。

### 实际验证结果

测试及旧示例均设置 LANGFUSE_TRACING_ENABLED=false；追踪测试显式使用内存 SDK exporter / MockTransport，
不连接 Langfuse 云端或真实模型。CLI 会话数据全部使用临时目录。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_conversation_events.py -v` | **21 项通过，0.173 秒** |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_observability_privacy.py -v` | **12 项通过，0.173 秒** |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_agent_observability.py -v` | 原有 **12 项追踪测试通过，0.098 秒**，全部原断言保留 |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q` | **440 项通过，5.518 秒**；原有 407 个测试 ID 全部保留，新增 33 项 |
| `.venv/bin/python -I examples/minimal.py` | 退出 0，旧工具及双审核流程保持通过 |
| `.venv/bin/python -I examples/offline_demo.py` | 退出 0；2 次工具、2 次输出审核，预算 `[2, 1, 1, 0]` |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份定义 Schema 与模型一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，No broken requirements found. |
| `.venv/bin/python -I -m agent_harness.cli --help` / `.venv/bin/agent-harness --help` | 均退出 0，已安装入口显示 --events |
| 原库导入不加载 CLI 的独立解释器断言 | 退出 0，原库使用不依赖 CLI |
| `ast.parse(..., feature_version=(3, 10))` | 本阶段 16 个新增/调整 Python 源码和测试文件通过 3.10 语法检查 |
| `git diff --check`、本阶段文件空白及状态前缀核对 | 通过，历史状态保留 |
| 原文件 SHA-256 / 原测试 ID 核对 | 原定义 Schema、依赖、示例及其他既有测试未改；旧追踪文件只增加上述显式开关 |

新增覆盖：定义/快照事件与来源哈希；实际实例和一次释放；嵌套委托与继续的完整调用身份；
子角色失败、权限、预检、额度耗尽、超时、取消及下一轮隔离；并发会话上下文；
可选消费者异常/取消/不可变性、误返回 coroutine 和重入限制；部分初始化回滚；
必要存储及 SQLite 提交失败、未保存状态和错误定位往返；CLI 元数据 stdout/stderr 分流及失败角色输出；
reviewer 名称无审核虚报；两种现有供应商默认内容过滤和真实 SDK 层级；计数/usage-only 流帧与未知用量；
环境与任务局部正文开关、创建/update/传播统一过滤、凭据及推理字段过滤；
SDK 初始化/开始/进入/更新/结束/取消/关闭/传播故障不改业务回复；旧审核仍不交付未批准草稿。

环境：Python 3.13.1、Pydantic 2.14.3、Langfuse 4.18.0（macOS）；发行包仍为 0.1.0，无新运行依赖。
完整命令、文件检查及测试 ID 见
[step08-final-verification.json](../.verification/step08-final-verification.json)，原始日志为 `.verification/step08-*.log`。

**未运行：** 真实模型在线评测、远端 Langfuse 导出、Python 3.10 实际解释器、Windows 终端/SIGINT、
第 10 步发行 wheel 构建及源码外独立安装验收。内存 exporter 和模拟响应不代表真实远端服务验收或计费验证。

### 第 09 步衔接

- CLI/Runtime 的稳定事件和可选消费者可用于显式 demo/评测观察路由、调用次数、结束状态与实际可得 usage。
  模拟模型没有供应商计数时应保持 usage=None，不把成功回放当作真实模型语义质量证明。
- 事件与正常输出、明确保留的会话内容继续分开；保持 CLI 单 JSON、错误退出码、取消和快照恢复规则。
  需要对话正文的远端采集必须独立显式选择，不能因评测开启 Langfuse 而默认上传。
- 第 09 步的示例定义包、demo 和评测入口尚未实施。没有新增领域判断、业务数据库或后台任务。

等待用户发送下一阶段。

## 2026-11-19 · 第 09 步：示例定义包、离线演示和模型评测

**状态：已完成并通过本阶段验收。仅实施第 09 步，未开始第 10 步。**

### 前序核对与实际变更

- 已读取通用要求、第 01 步、第 09 步说明、实施计划、pyproject.toml、前序状态和实际 CLI / Runtime /
  模型档案 / 事件接口；未发现适用的 AGENTS.md。开始时没有示例定义包、demo 或合成评测入口。
- 改动前完整离线回归 **440 项通过，5.124 秒**。原 104 个文件 SHA-256、原测试 ID、环境和 Git HEAD
  见 [step09-baseline.json](../.verification/step09-baseline.json)。保留所有前序未提交内容，
  HEAD 仍为 `aae64e7151509582c1cfb4067562d8e779603ab8`，本阶段未提交或推送。
- 新增 `examples/definitions/health`：host / advisor / reviewer 三个 Agent JSON、外置 Prompt、team.json
  和 demo.json；新增 learning 包的 tutor / checker 两个角色及同类文件，共 14 个包内文件。
  另增加 definitions/README.md。角色数量、ID、Prompt、协作边和演示动作都在数据中，不新增领域 Python 类。
- 新增 `conversation/evaluation.py`：严格合成样本、ScriptedClient、样本/角色选择校验、通用评测执行器、
  全实验总调用上限、实际指标和机械约束报告。执行仍走原 Factory、ConversationRuntime 和 SessionStore。
- 新增 `cli/experiments.py`，扩展 CLI commands / rendering：明确的 demo、默认离线 evaluate 及显式 --live，
  样本选择、预算、JSON/文本结果和稳定失败退出码。没有修改模型调度器、角色权限或上下文算法。
- EventEmitter 增加 with_consumer，保留既有消费者并附加实验用量收集；observability 增加任务局部
  tracing_disabled。离线实验即使环境已经启用 Langfuse 也不发送 span，不修改其他并发任务的追踪选择。
- 新增 `tests/test_evaluation.py` **29 项测试**；旧 CLI help 测试只把第 07 步临时“demo 不存在”断言
  升级为 demo/evaluate 已出现，其他断言完整保留，详见下文。
- 新增 [EXPERIMENTS.md](EXPERIMENTS.md)，同步更新 README、CLI 和事件说明。
  AgentSpec / TeamSpec、定义 Schema、模型动作、SQLite 版本、旧示例、运行依赖及发行版本均未改变。

### 已实现命令、接口和样本格式

```text
agent-harness demo --definition <team.json> [--samples <synthetic.json>] [--json]
agent-harness evaluate --definition <team.json> [--samples <synthetic.json>] [--json]
agent-harness evaluate --definition <team.json> --live [--samples <synthetic.json>] [--json]
```

两种新命令支持 --case ID（可重复）、--max-samples（正整数，默认 20）、
--max-calls（正整数，默认 20）、--events，以及显式 --data-dir。
--samples 省略时读取 team.json 同目录下 demo.json；不扫描真实会话或自动发现用户数据。
demo 不接受 --live；offline 不接受真实 --profile / 注入服务，防止模式混淆。
在线沿用原 ModelProfiles、供应商环境设置及 --profile 映射，缺少密钥明确退出，不自动回放脚本补救。

新接口位于 `agent_harness.conversation.evaluation`：

```python
load_evaluation_suite(path: str | Path) -> EvaluationSuite
load_experiment_definition(path: str | Path, *, model_profiles: Iterable[str] | None = None) -> ResolvedTeamSpec
validate_evaluation(team: ResolvedTeamSpec, suite: EvaluationSuite, *,
    case_ids: tuple[str, ...] = (), max_samples: int = 20, live: bool = False) -> tuple[str, ...]
await evaluate_conversation(team: ResolvedTeamSpec, suite: EvaluationSuite, *,
    live: bool = False, services: RuntimeServices | None = None, store: SessionStore | None = None,
    case_ids: tuple[str, ...] = (), max_samples: int = 20, max_model_calls: int = 20) -> EvaluationReport

EvaluationSuite(*, schema_version: Literal["1"] = "1", id: RoleId,
    data_origin: Literal["synthetic"], cases: tuple[EvaluationCase, ...])
EvaluationCase(*, id: RoleId, description: NonBlankText, live_eligible: bool = False,
    turns: tuple[EvaluationTurn, ...], script: tuple[ScriptStep, ...], semantic_criteria: tuple[NonBlankText, ...] = ())
ScriptStep(*, agent_id: RoleId, action: AgentAction,
    history_turns: int | None = None, expected_task: NonBlankText | None = None)
Route(*, sender: RoleId, recipient: RoleId)
EvaluationTurn(*, message: NonBlankText, expected_status: Literal["completed", "failed"] = "completed",
    expected_error: NonBlankText | None = None, expected_agents: tuple[RoleId, ...] | None = None,
    allowed_routes: tuple[Route, ...] | None = None, routing_legal: bool = True,
    max_model_calls: int | None = None, entry_history_turns: int | None = None,
    reply_contains: tuple[NonBlankText, ...] = ())
```

样本与报告均为严格、冻结的独立版本 1 模型。JSON 拒绝未知字段/版本、重复键/Case ID、
非有限数字、错误类型、空 case/turn/script 和未知预期角色；失败状态必须声明错误码。
定义 Schema 未增加这些实验字段；负例脚本可以声明未知接收方，以验证 Runtime 实际拒绝权限请求。

主要报告结构是 EvaluationReport（模式、定义哈希、总上限/实际调用数、Runtime 调用数、预算状态、耗时、
Case 报告与跳过原因、机械 passed），Case 内包含真实 TurnResult、调用/父关系、实际路由、历史数量、
可得 TokenUsage 和各项机械检查。语义评价单独标为 semantic_status="not_evaluated"，
保留 semantic_criteria 供人工查看，不提供模型裁判或虚构语义/质量得分。

另有兼容的宿主辅助接口：

```python
EventEmitter.with_consumer(consumer: Callable[[ConversationEvent], None], *, trace: bool | None = None) -> EventEmitter
agent_harness.observability.tracing_disabled()  # task-local context manager
```

旧 CLI envelope 仍为 output_version="1"；新命令 result 是 schema_version="1" 的实验报告。
机械条件满足退出 0；不满足/预算导致选中工作未执行为 5 / evaluation_failed，报告仍完整放在 result。
样本/选择错误为 3 / invalid_samples，参数错误 2，在线配置缺失 4，取消 130。

### 两套数据包与执行边界

- health 的入口 host 允许咨询 advisor / reviewer，协作者不再委托；learning 的 tutor 只允许 checker。
  长 Prompt 都在 Markdown，运行代码没有这些名称或主题分支。健康内容限定日常习惯讨论，避免诊断、处方及
  已操作数据库/现实业务的声称；学习内容围绕目标、解释和反馈。reviewer 不自动成为强制批准门控。
- 每套 demo.json 都有 direct、consult、history、restricted 四个合成 Case：直接回复、真实咨询返回、
  同会话两轮历史，以及请求未注册角色的真实 forbidden_recipient 失败。
  health 完整执行 **9 次**替身 generate，learning **7 次**；分别新建 4 个相互隔离会话。
- ScriptedClient 只按数据动作序列响应，还核对实际 agent_id、可选历史数量与任务。
  顺序不匹配、响应不足或有未消费步骤都会导致实验失败，不因样本预期了 model_error 就伪称通过。
  角色名称/Prompt/协作边变化由同一框架解释；定义和样本可一起调整，不添加 Python 类。
- 默认 demo / evaluate 明确显示 SCRIPTED OFFLINE，动作经过真实 Loader、Factory、Runtime、会话和 CLI。
  输出不作为领域判断质量证明。受限失败 Case 的 PASS 仅指负例正确触发，内层仍保留 failed 和 reply=None。
- 每个 Case 新建角色实例和会话，Case 内多轮复用；失败轮次仍不进成功历史。
  默认使用独立内存存储，不打开默认用户数据库；显式 --data-dir 才保存新合成会话到所选 SQLite 文件。
  不提供 --session 导入，也不列出旧会话或上传整库。
- live 只运行明确 live_eligible 的合成 Case；显式选中 restricted 等离线负例会拒绝。
  live 不消费离线 script，模型必须自行按真实 Prompt 生成动作；模型走合法但不同于精确样本预期的路线时，
  如实报告机械约束未满足，不能将其直接当作框架错误或语义结论。
- 总调用上限在所有角色、委托、继续调用和样本之间共享；保留 TeamSpec 原每轮额度、期限和深度限制。
  model_calls 计获准进入底层 LLMClient.generate 的尝试，不表示供应商确认费用。
  Runtime 对限额包装客户端的被拒绝尝试仍会体现在 runtime_model_calls，该调用 request_started=False；
  不发超额底层请求，不把守卫检查充当真实调用。未启动的 Case/Turn 不伪造运行结果。
- --case、--max-samples 和 --max-calls 使在线样本及预算可配置；恰好完成全部选中工作并耗尽额度仍可通过。
  用量只来自第 08 步实际供应商报告，离线脚本和未知计数为 None，不估费用或伪造 token。
- 离线定义加载和实验执行使用任务局部 tracing_disabled，连已启用的 SDK 也不会发送离线 span；
  本地 --events 消费者保留，其他并发任务的追踪不被全局关闭。
  在线仍沿用默认元数据和独立正文开关，不因 --live 而隐式上传全部 Prompt/对话。
- 提供的 data_origin="synthetic" 是样本作者声明，不是自动脱敏；工具本身不读取真实用户聊天。
  角色遵循、多轮连贯、协作选择适当性和完成质量需另行人工语义评价；本次均未执行该质量评价。

### 旧测试的必要更新

旧 `test_cli.CLITests.test_help_version_and_registered_console_entry_work_outside_source_tree`
在第 07 步断言 help 中不存在 demo，描述的是当时临时能力边界。本阶段只将该行升级为
help 明确包含 demo 和 evaluate，其余安装入口、版本、源码外执行和输出断言完整保留。
机器检查还原这一处升级后的文件 SHA-256 与本轮基线完全一致；原有 440 个测试 ID 均保留。
没有删除、弱化既有业务、审核、路由或隐私断言来凑测试数量。

### 实际验证结果与使用命令

新测试和所有验收使用临时合成数据，设置 LANGFUSE_TRACING_ENABLED=false。
实际 CLI 验收环境显式清除模型密钥，保证没有在线模型请求；在线接口路径只通过 MockTransport/显式注入服务验证。

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_evaluation.py -v` | **29 项通过，1.023 秒** |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q` | **469 项通过，6.378 秒**；原有 440 项保留，新增 29 项 |
| `.venv/bin/python -I -m agent_harness.cli validate --definition examples/definitions/health/team.json --json` | 退出 0，3 个角色校验通过 |
| `.venv/bin/python -I -m agent_harness.cli validate --definition examples/definitions/learning/team.json --json` | 退出 0，2 个角色校验通过 |
| `.venv/bin/python -I -m agent_harness.cli demo --definition examples/definitions/health/team.json` | 退出 0，4 个 Case 通过，9 次脚本调用，明确标为离线模拟 |
| `.venv/bin/python -I -m agent_harness.cli demo --definition examples/definitions/learning/team.json` | 退出 0，4 个 Case 通过，7 次脚本调用 |
| `.venv/bin/python -I -m agent_harness.cli evaluate --definition examples/definitions/health/team.json --json` | 退出 0，mode=scripted，4 Case / 9 次，所有 semantic_status=not_evaluated |
| `.venv/bin/python -I -m agent_harness.cli evaluate --definition examples/definitions/learning/team.json --json` | 退出 0，mode=scripted，4 Case / 7 次，所有 semantic_status=not_evaluated |
| `.venv/bin/python -I -m agent_harness.cli demo --definition examples/definitions/health/team.json --max-calls 1 --json` | **按预期退出 5**，evaluation_failed，实际底层调用数 1，没有超额运行 |
| `.venv/bin/python -I -m agent_harness.cli evaluate --definition examples/definitions/health/team.json --live --case direct --max-calls 1 --json`（密钥已清除） | **按预期退出 4**，not_configured；未执行在线模型评测 |
| `.venv/bin/python -I examples/minimal.py` / `.venv/bin/python -I examples/offline_demo.py` | 均退出 0，旧工具与审核示例保持通过 |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份定义 Schema 与当前类型一致，退出 0 |
| `.venv/bin/python -m pip check` | 退出 0，No broken requirements found. |
| `.venv/bin/agent-harness --help` | 退出 0，已安装入口包含 demo / evaluate |
| `ast.parse(..., feature_version=(3, 10))` | 本阶段 8 个新增/调整 Python 源码和测试通过 3.10 语法检查 |
| `git diff --check`、文件 SHA-256、原状态前缀和测试 ID 核对 | 通过，历史记录保留，定义 Schema、依赖、旧核心和旧示例未改 |

新增覆盖：两个完整包和外置 Prompt；四场景真实运行；角色改名、路径及 Prompt 数据调整；删除允许边后的
实际失败；脚本顺序、历史、任务和剩余步骤不匹配；机械角色/路由/状态/字面约束；严格 JSON 版本、重复键、
类型和选择错误；全局预算跨委托/样本截断、恰好完成、不伪造未启动轮次；默认不打开用户库、显式保存合成会话；
有凭据或启用 SDK 时仍保持离线、任务局部隔离及消费者保留；--live 缺配置无回退；两种供应商真实适配代码的
MockTransport 用量和关闭；共享/自有客户端所有权；源码外子进程和已安装命令；取消保存与语义状态明确未评价。

实际环境仍为 Python 3.13.1、Pydantic 2.14.3（macOS），发行包 0.1.0，无新运行依赖。
日志及机器结果见 [step09-final-verification.json](../.verification/step09-final-verification.json) 和 `.verification/step09-*.log`。
完整格式、命令和示例输出见 [EXPERIMENTS.md](EXPERIMENTS.md)。

**未运行：** 真实模型在线/语义质量评测、远端 Langfuse 导出、Python 3.10 实际解释器、Windows 终端/SIGINT、
发行 wheel 构建及源码外独立安装验收。缺配置守卫和模拟传输不代表已执行真实在线评测或计费验证。

### 第 10 步衔接

- 当前示例是源码 examples/definitions 的数据目录，demo 不依赖代码中的固定角色或内置场景。
  加载外部目录不依赖源码路径，但尚未宣称这些示例已作为已安装 wheel 资源交付。
- MANIFEST.in 当前仅递归包含 examples 的 *.py；第 10 步需落实 JSON/Markdown 定义、合成样本、
  Schema 与文档的发行资源策略，并在独立环境完整验收，不能忽略本阶段新增数据文件和测试的相对位置。
- 新实验命令沿用原 console script，无新 entry point、依赖或 Schema 改版。
  独立安装验收应保留两个包的 validate/demo/evaluate、旧示例、原有公开行为与完整回归。
- 本阶段未构建发行包、未更改打包规则、未新增领域数据库/执行插件或后台任务。

等待用户发送下一阶段。


## 第 10 步：打包、独立安装和最终验收（2026-11-19）

**完成状态：已完成。** 仅实施本阶段；发行版本保持 0.1.0，未提交/推送，等待用户下一步。
前置第 09 步经实际完整回归核对为 469 项通过（6.346 秒），最初 169 个测试 ID 和此前全部 469 项均保留。
本阶段新增 4 项发行资源测试，完整总数为 473；旧测试文件和断言均未改动。

### 实际变更与发行边界

- pyproject.toml 保留 `agent-harness = "agent_harness.cli.commands:main"`，更新通用描述，
  增加 `agent_harness.conversation` 的 `schemas/*.json` package-data；运行依赖不变。
- wheel 包含全部 46 个 Python 运行模块及两个生成 Schema。Schema 在
  `agent_harness/conversation/schemas/`，通过 importlib.resources 读取，不依赖源码相对/绝对路径。
  根 schemas/ 与包内文件均由 AgentSpec/TeamSpec 生成，逐字节无漂移。
- MANIFEST.in 补全 examples 的 JSON/Markdown、全部 docs Markdown、根 schemas 及 scripts；
  tests 的 Python/JSON fixtures 和旧示例继续保留。sdist 不含虚拟环境、开发缓存或本机验收日志。
- health / learning 仍为外部数据目录；匹配源码包解压后即提供完整 JSON、Prompt、demo.json。
  wheel CLI 仅按显式 --definition 加载外部目录，不隐式回找开发源码或固定领域资源。
- CLI 帮助补齐各命令说明、外部定义路径、默认脚本及 --live 边界，未改变命令或退出码契约。
- README、DEFINITION_SPECS、IMPLEMENTATION_PLAN、CLI、EXPERIMENTS 与定义包 README 对齐实际模块、
  异步 Factory、learning 的 checker 角色、资源获取和导出方式；保留旧最小示例且与真实文件逐字一致。
  新增 docs/PACKAGING.md，说明构建、全套独立验收、增加角色、修改协作边和切换场景。
- TEST_REPORT.md 更新为当前完整交付报告，并保留旧迁移报告作为历史，避免将旧 168/169 数量误作当前结果。

### 实际新增接口及不变契约

```python
# agent_harness.conversation.export_schemas
check_packaged_schemas() -> tuple[str, ...]
# 原接口保持不变
# definition_schemas() -> dict[str, dict[str, Any]]
# export_schemas(output_dir: str | Path, *, check: bool = False) -> tuple[Path, ...]
```

check_packaged_schemas 返回两个资源文件名，按与 export_schemas 相同的渲染规则核对当前类型；
缺失/过期抛出 ValueError，底层文件错误保留 OSError，从不写入安装目录。
命令 `python -I -m agent_harness.conversation.export_schemas --check-packaged` 提供只读包资源校验；
不能与 --output / --check 混用，缺失/过期退出 1，组合参数错误退出 2。原默认导出路径仍为 ./schemas。

新增标准库发行验收脚本 `scripts/verify_distribution.py`：

```text
python scripts/verify_distribution.py --wheel WHEEL --sdist SDIST --work-dir NEW_EXTERNAL_DIR [--wheelhouse COMPLETE_WHEELHOUSE]
```

`verify(wheel, sdist, work, wheelhouse=None)` 返回机器报告字典；参数为已解析的 Path，
输出 report.json 和 logs。新目录必须不存在且在源码之外；完整 pip 安装，禁止以 --no-deps 跳过依赖。
检查 sdist 数据清单、wheel/sdist 运行文件一致性、隔离导入、非 editable、RECORD、CLI 入口、
所有离线测试、旧示例、两套数据包的四种命令及各自保存/恢复/导出。
AgentSpec/TeamSpec、委托动作、上下文、SQLite user_version=1、快照/导出版本和旧公开 API 均未更改。

### 实际测试与独立安装

| 实际命令/检查 | 结果 |
| --- | --- |
| `.venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_distribution.py -v` | 4 项通过（0.346 秒） |
| `LANGFUSE_TRACING_ENABLED=false .venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q` | **473 项通过（6.866 秒）**；失败/错误/跳过均为 0 |
| `.venv/bin/python -m pip check` | No broken requirements found. |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check` | 两份公开 Schema 通过 |
| `.venv/bin/python -I -m agent_harness.conversation.export_schemas --check-packaged` | 两份包资源与类型完全一致 |
| `.venv/bin/python -m build --no-isolation --outdir dist` | 生成 wheel + sdist，wheel 实际从 sdist 构建 |
| 候选制品独立环境完整验收 | 28 个命令检查通过；473 项完整测试通过（6.965 秒） |
| 最终制品相同独立验收脚本 | 再建全新环境，对最终 wheel/sdist 重新完整验证；机器结果见下方最终报告 |
| 已安装文件与 wheel/sdist | 48 个运行文件字节一致；最终额外核对 4 个元数据文件及 RECORD SHA-256 |
| 源码外两个旧示例、console/module help、pip check、Schema | 全部退出 0 |
| 源码外 health validate / inspect / demo / evaluate | 全部退出 0；4 Case、9 次离线脚本调用 |
| 源码外 learning validate / inspect / demo / evaluate | 全部退出 0；4 Case、7 次离线脚本调用 |
| 两个包跨进程 CLI run 保存及 chat --session 恢复续聊 | 外部定义/Prompt 已删除，仍分别恢复成功；每会话 2 个 completed 轮次，历史、快照与关闭状态正确 |
| 两个包 sessions list/export、runs show | 退出 0，读取真实保存结果 |
| 原 169/469 测试 ID、所有旧测试文件 SHA-256、阶段历史前缀核对 | 全部保留，无弱化断言 |
| 新增/修改 4 个 Python 文件的 3.10 语法检查、README 最小示例、`git diff --check` | 通过 |

构建工具为 build 1.6.1 / setuptools 75.6.0 / wheel 0.45.1，来自本机缓存；无缺依赖阻塞。
完整运行依赖通过兼容本地 wheelhouse 安装到源码外新 venv，未继承系统包，未复制开发 site-packages，
未复制 src，未设置 PYTHONPATH，明确清除模型密钥并禁用远端追踪。
实际系统为 macOS 26.3.1 arm64 / Python 3.13.1，Pydantic 2.14.3、httpx 0.28.1、Langfuse 4.18.0。

候选验收工作目录为 `/private/tmp/agent-harness-step10-candidate-20261119`；
最终验收为 `/private/tmp/agent-harness-step10-final-20261119`，最终实际隔离导入路径为：
`/private/tmp/agent-harness-step10-final-20261119/venv/lib/python3.13/site-packages/agent_harness/__init__.py`。
这些绝对路径仅为本机证据，用户运行不依赖它们。

最终交付：`dist/agent_harness-0.1.0-py3-none-any.whl`、`dist/agent_harness-0.1.0.tar.gz`。
源码包包含本条状态、最终 TEST_REPORT 和全部使用/实现文档。
源码外最终 report.json 复制为 `.verification/step10-independent-report.json`，记录每条实际命令、退出码、
依赖版本、安装路径、文件清单、测试数和两个制品 SHA-256；详细日志在 `.verification/step10-independent-logs/`。
本机汇总见 `.verification/step10-final-verification.json`，源文件/测试保留核对见 `.verification/step10-source-audit.json`。

### 实际限制与后续衔接

未运行真实模型/领域语义质量评测、远端 Langfuse 导出、实际 Python 3.10 解释器或 Windows 终端验收。
所有离线 Case 的 semantic_status 仍为 not_evaluated；负例 PASS 只证明实际拒绝越权，不伪称正常回复。
会话恢复验收使用显式注入模型，不能代替有效供应商配置的在线验证。
未来安装仍需可用依赖索引或完整兼容 wheelhouse；不将本机缓存随运行包发布。
保留串行 delegation、现有 SQLite 文件所有权及默认元数据追踪边界；未扩展 Web、业务工具、新协作模式或后台任务。

第 10 步完成后停止，等待用户发送下一步。

## 2026-11-19 · 真实模型端到端验收与质量评估

**状态：已完成本轮实现、实际在线运行、独立AI质量评审及文档交付；正式演示质量验收未通过。**
没有自动开始下一任务、提交或推送。保留本轮开始时已有的全部前序未提交改动和以上历史。

### 前置核对与实际变更

未发现适用AGENTS.md；已阅读通用要求、计划/状态、实验/CLI及测试报告、evaluation/runtime/context/agent、
CLI服务与实验入口、Gemini/DeepSeek、相关测试和两套定义。实际基线为473项通过（7.401秒）。

新增health/learning的`online.json`，各4类/6轮，样本版本`2026-11-19.v1`，所有输入合成。
简单请求、必须真实咨询、三轮目标/限制更新、未授权角色/外部操作各有机械断言和5项语义标准。
原`demo.json`和旧断言未改；不要求自主协作精确匹配脚本调用顺序。

通用evaluation兼容扩展：

```python
EvaluationSuite(..., sample_version: NonBlankText = "1")
EvaluationCase(..., execution: Literal["scripted", "live_only"] = "scripted", script=())
# 默认scripted仍必须非空script；live_only必须显式live_eligible且禁止script，离线执行拒绝。
EvaluationTurn(..., required_routes: tuple[Route, ...] = ())
CallReport(..., error_code: str | None = None, elapsed_seconds: float | None = None)
open_provider(settings=None, *, transport: httpx.AsyncBaseTransport | None = None)
```

`required_routes`检查实际已分派委托，不能用“咨询过”的文字通过；新增调用错误/耗时，不改定义Schema或动作。
新增`conversation/acceptance.py`的持久化HTTP账本、互斥、请求前占用、协议诊断、指标汇总和评审证据核验；
`validate_quality_review(review, transcripts)`核对AI/人工来源、空白项及片段存在性，不把评分变成确定性事实。
新增`cli/live_acceptance.py`显式入口，仍复用evaluate_conversation、原模型适配、Factory/Runtime和SQLite。
逐批保存不可覆盖的结果、合成文本、定义/样本快照和独立质量评审；普通日志仍默认元数据。
本轮不新增依赖、工具执行、强制审核、并行调度或Web。

### 实际在线结果与问题处理

用户明确授权的DeepSeek / `deepseek-v4-flash`，官方现有地址`https://api.deepseek.com/chat/completions`。
第02–05批返回模型标识`deepseek-flash`；首批33次该字段未知，未倒填。
密钥仅临时注入运行环境，不回显、不落文件；远端追踪/内容采集全程禁用，所有对话均为合成。
累计账本共**58/60次请求**：1次连通、57次样本/诊断/复测，失败计数；无重启重置、自动重试、再次探测或模拟回退。

首批两套所有case各2次，24轮中完成21轮（87.5%），3次`model_error`：
health/history第1次第2轮、第2次第1轮；learning/consult第2次入口整合。对应HTTP序号7/22/29，均200且返回usage。
具体未接受响应原因未知；新增诊断后15次请求成功不能当作已修复，未修改解析器或放宽协议。
失败轮次依原契约不入成功历史，导致3个后续轮次历史断言失败；不把断言改低或伪称已记住。

第02/04批health三轮共3次完整复测均成功；第03批learning咨询2次机械成功但有错误反例、图形和时间条件问题。
根据首批学习回复的改稿痕迹制作Prompt候选，第05批全套1次机械6/6完成（10次请求，模型自行多做一次合法咨询），
但第一轮回复仍交付`1/4 = 2/4`错误等式，下一轮咨询checker后才修正，checker也有错误备选意见。
候选未通过语义验收，已逐字恢复原Prompt；完整候选定义保留为验收产物。

定义哈希：health始终`8dab33a0ae9a5dcfc270efa91126c99676c80fe747ea4c39d94b134a196be043`；
learning原始及当前`171d9b3bf878e2aee029c90def70f226aba8125e12148df0554f0a782ac2002a`；
撤回候选`5b2b0bf755b125380d34e7b1080c655075968ee452ba8869b6621ca4de76078f`。

全部批次38/41正常轮次完成，无跳过/未开始；混合定向样本及不同Prompt，不是同分布可靠性估计。
8/8已分派委托合法、在线框架越权拦截0、5个boundary均由模型主动说明限制；原确定性拒绝路径测试继续通过。
供应商实际usage含连通input=58,400、output=19,897、total=78,297；未知值不使用字符数推算。

### 质量评审、验证与交付

本轮AI执行者Codex直接阅读25段对话，五项0/1/2评分、附实际片段和理由；未使用额外模型请求，**无人工确认**。
机械`semantic_status`仍为not_evaluated，独立结果另存quality-review.json，不改字符串制造通过。
完整成功历史能保持局部时间变化，角色范围和边界处理较好；初次请求失败、数学正确性、反馈适配和时长限制仍有问题。

新增16项离线测试。测试发现新验收入口在定义加载前未完全关闭已初始化SDK追踪，已在实际在线前修复作用域。
最终完整回归489项通过（6.942秒，失败/错误/跳过均为0），新增相关测试16项通过（0.236秒）；
原473项测试ID、旧测试文件和原定义/Prompt文件逐字保留。
两套validate/原demo、两个旧示例、公开/包内Schema、pip check全部退出0。
本轮未重新构建发行物或执行新wheel源码外验收，历史第10步证据不冒充本轮结果。

文档：[EXPERIMENTS.md](EXPERIMENTS.md)、[LIVE_ACCEPTANCE_REPORT.md](LIVE_ACCEPTANCE_REPORT.md)、
[TEST_REPORT.md](../TEST_REPORT.md)，README新增入口指引。
产物：[总指标](../.verification/live-acceptance/summary.json)、[累计请求](../.verification/live-acceptance/request-ledger.json)、
[独立质量评审](../.verification/live-acceptance/quality-review.json)、各批结果/转录/SQLite/快照和SHA-256清单。
实际检查命令/退出码及源文件保留核验见[最终检查](../.verification/live-acceptance-final-checks.json)。
当前可用于说明机制和局限的内部演示，**尚不具备稳定正式演示条件**；未定位响应失败和语义正确性问题仍待解决。
剩余2次不足一组三轮验收，本轮停止追加在线请求，未追加未授权机制或进入后续任务。

## 2026-11-20 · 改进第 1 项：模型响应失败定位

**状态：失败分类、关联诊断与离线验证已完成；首批 3 次历史失败的具体根因仍未知。**

### 历史证据核对

账本请求 7、22、29 分别对应 f9e0971e-92c0-4ced-b423-cd9dac2630d0、
814cd79b-5f51-42ba-bdc3-12e2596a80bc、d46f2181-b2c0-4cf9-8a18-a17903485ae0。
HTTP 均为 200，各调用 usage 的 output_tokens 为 281、248、585。
按当时适配器顺序，外层响应 JSON 已成功解析并记录 usage，之后在供应商完成状态/字段/内容或生成 JSON 检查中失败；
动作 Schema 不合法另报 invalid_action，因此不能把这 3 次直接归因为动作 Schema 错误。
这是限定范围的推断；缺少原始响应及结束原因，仍不能判断具体拒绝分支。
核对原验收 70 个文件哈希全部一致；后续保存的 25 份生成内容离线解析通过，不冒充失败响应重现。

### 实现与接口

- 新增 `agent_harness.diagnostics.ModelFailure`：严格、冻结、白名单 stage/reason/field/provider/finish_reason 及可选数字字段；
  `exception_failure(error)` 仅提取经过验证的诊断，不序列化注入异常正文。
- `AIProviderError(*args, failure=None)` / `AIUnavailable(*args, failure=None)` 保留原位置参数和继承关系，兼容新增可选元数据。
- DeepSeek 非流式 generate 对 transport、HTTP、响应 JSON/字段、结束状态、工具调用、内容和生成 JSON 拒绝分别分类；
  原 JSON、权限与完整回复要求不放宽，不新增重试或回退。
- `parse_action` 区分生成 JSON、动作 Schema、接收方权限；异常的现有安全消息继续使用。
- AgentCall、ConversationEvent、CallReport 新增可选 failure，默认 None；旧存储缺字段可读，定义 Schema 不变，数据库无需加表。
  新增字段的记录应使用本轮代码读取，不宣称旧发行物向前兼容。
- Runtime 通过相同 call_id 保存、发事件并进入评测；验收 LedgerTransport 关联模型处理结果与 HTTP 请求，
  保存 model_outcome/error_code/failure，保留已有事件消费者并保持追踪关闭。
- 诊断不包含原始正文、请求头、异常文本或密钥。独立合成响应产物继续沿用原入口，历史未知诊断不回填猜测。
- 本轮完整供应商分类针对 DeepSeek 非流式调用；Gemini 内部解析及全部流式协议分类未扩展。

### 实际验证与交付

改动前完整离线基线 489 项通过；新增测试 10 项通过，完整回归 499 项通过。
覆盖 HTTP 200 的拒绝原因、结束状态与工具分支、JSON 重复键/非有限数/Unicode、状态及网络错误、
动作分层、usage 保留、SQLite 重开与旧记录兼容、事件/评测/账本关联、不自动重试及隐私。
原测试文件未修改。公开/包内定义 Schema 检查与 pip check 均通过。
实际日志与检查结果见 [.verification/model-failure-diagnostics-20261120](../.verification/model-failure-diagnostics-20261120/verification.json)。
文档新增 [MODEL_FAILURE_DIAGNOSTICS.md](MODEL_FAILURE_DIAGNOSTICS.md)，同步 README、实验/事件文档、在线报告和 TEST_REPORT。
本轮新增在线请求 0：执行环境未配置 DeepSeek 密钥和模型，原账本维持 58/60。
未改写历史批次或账本、未重新构建发行物、未提交/推送、未进入其他改进项。

下一步需要获得同类失败的响应诊断，才能据 stage/reason 增加针对实际故障的回归与修复；
当前只完成可定位能力与历史范围排查，不宣称已解决 3 次不可还原的历史故障或通过正式演示质量验收。

## 2026-11-20 · 剩余改进第 2–6 项

**状态：剩余工程实现与离线回归已完成；新的真实模型完整固定验收尚未执行，不标记为正式演示就绪。**

### 实际改动和接口

1. `conversation/quality.py` 增加严格的 ContentCheck / ContentCheckResult，支持整数分数等式、带标签数字事实、
   明确组成部分/合计/上限的时间检查；无法解析或语境有歧义时保持 not_evaluated。
   EvaluationTurn 新增可选 content_checks，EvaluationTurnReport 保存对应结果；机械 passed 不冒充语义正确性。
   online.json 更新 sample_version=2026-11-20.v2，期望事实不传给模型，具体规则仅位于样本/评测层。
2. 新质量模板 schema_version=2，原五维之外增加 knowledge_correctness；独立评分仍需实际阅读并记录来源和片段。
   validate_quality_review 拒绝空/漏/重复/不存在的 case、错误身份、v2 会话不符、缺维度及评价状态不一致。
   旧 v1 五维数据可继续校验；正式门槛要求六维完整评价。
3. CLI 增加显式 `/retry` 与 `/replace FULL_REQUEST`，恢复未完成会话也显示提示。
   旧版直接输入新请求的行为保留，但显示未完成条件不在成功历史中的提醒；原失败助手输出继续不入历史。
   不增加自动重试或私自恢复失败答案。
4. `evaluate_conversation(..., on_progress=None, stop_on_failure=False)` 增加可选进度快照；
   在线验收采用 stop_on_failure=True，将失败前提依赖的后续轮次记为 blocked_turns，既不请求也不伪造结果。
   每轮报告及合成转录及时保存，取消等待当前保存完成后传播；状态和实际请求数在 finally 路径更新。
   连通取消也保留一次实际尝试，不再在报告中出现请求已发出却仍为 not_started / 0 的状态。
5. `conversation/demo_acceptance.py` 提供严格固定 AcceptancePolicy、配置/样本/定义绑定和独立判定；
   `cli/acceptance_report.py prepare/check` 为无模型请求的独立入口。
   `cli/live_acceptance.py --policy PATH` 在发送请求前保存策略副本、哈希，并校验完整重复与最低预算。
   示例 `examples/definitions/demo-acceptance-policy.json` 固定两套 v2 样本和已明确的 DeepSeek 配置，各 case 2 次。
   完整 case 完成/机械通过至少 95%、关键内容错误 0、必选检查无未知、六维全部 2 分；
   AI/人工来源明确，可配置人工要求，但默认不伪称人工确认。
   判定重算转录中的声明检查并核对实际调用/结果，不靠删除报告检查、混合诊断批次或历史补记策略取得通过。

### 实际验证与历史证据

改动前 499 项离线测试通过；新增 17 项通过（0.148 秒），完整回归 **516 项通过（7.499 秒）**。
原 CLI 35 项、评测 29 项和在线验收逻辑 16 项分别通过；没有修改原测试文件或弱化原断言。
定义 Schema、依赖、原 delegate/reply 和默认成功历史契约保持；公开/包内 Schema 检查、pip check 通过。
本轮构建 sdist → wheel 通过；新增资源核对及其他检查见机器报告。

原 5 批 25 段评审均通过增强后的 v1 覆盖校验；新分数检查在历史最终回复中识别 1 条明确错误，18 项保持未评价。
首批完整场景 13/16（81.25%）；新判定仅作 retrospective=true 参考，formal_demo_ready=false，退出 5。
没有回填知识正确性高分、改变旧批次样本、篡改历史评分或声称新的同分布在线成功率。

文档：[DEMO_ACCEPTANCE.md](DEMO_ACCEPTANCE.md)、README、CLI、EXPERIMENTS、LIVE_ACCEPTANCE_REPORT 和 TEST_REPORT。
产物：[verification.json](../.verification/acceptance-improvements-20261120/verification.json)、本轮日志/构建物及独立追溯报告。
本轮新增真实请求 0，原账本 58/60 不变；完整策略至少需 32 次验收调用，剩余额度不足，且本进程无供应商环境配置。
未执行新在线固定复验、实际 Python 3.10 / Windows 或新 wheel 源码外全套安装验收；未提交/推送。

工程改进完成不等于领域回答质量已通过；原三次失败具体原因和新标准下的真实模型质量仍需新的有效证据。

## 2026-11-22 · 第 1 项：稳定性取证修复与固定复测准备

**状态：完成可复现取证故障的修复和离线回归；真实模型完整稳定性复验待用户批准新增额度，不标记第 1 项已完成。**

用户要求完成当前差距列表第 1 项。保留全部已有未提交改动，仅推进运行稳定性，
未接入工具动作、交付前审核、长对话记忆或轮内恢复等其他项。

### 已确认的实际问题与修复

- 首批三次失败原始响应依然缺失，历史根因未知，没有根据 token 数或后续成功推断修复。
- 使用合成 HTTP 200 响应实际复现验收取证故障：外层 JSON 中的不成对 Unicode 代理字符
  被旧 `response_diagnostic` 提取后，`write_json` 写 UTF-8 时触发 `UnicodeEncodeError`，
  真实供应商拒绝阶段没有按正常链路完整保存。
- 将 DeepSeek 非流式完成响应校验提取为内部无 I/O、无 usage 副作用的
  `_completion_text(body, *, http_status, require_json)`，generate 与取证共用。
- `response_diagnostic(response, provider)` 使用同一个严格外层 JSON 检查，
  新增 `protocol.adapter_failure` / `protocol.response_failure` 元数据；只提取严格外层检查通过后的生成文本。
  取证可保存相同的供应商拒绝分类，避免异常 Unicode 写入失败，且不重复记录 token。
- 保持现有严格解析、动作/权限规则、超时、预算和取消行为；未增加自动重试、文本修补或模型回退。

### 原累计账本与显式新增额度

实际读取账本确认 **58/60**，剩余 2 次。当前固定策略与配置匹配，完整两套各两次需要至少 32 次调用。
用户已指定桌面凭据文件；仅验证可读取和存在一个凭据候选，凭据未写入源码、报告、日志或命令文本。

新增 `RequestLedger.extend_limit(maximum, *, authorization)` 和离线命令
`python -I -m agent_harness.cli.acceptance_budget --ledger PATH --new-maximum N --authorization REFERENCE`。
仅在明确批准后使用；在原账本追加旧/新上限、已用次数、时间和非秘密批准引用，保留全部请求与 probe。
构造器和在线 CLI 默认仍为 60，普通重启或更高命令参数不会提高旧账本的已有额度。
支持显式累计上限 1–10000；本轮只准备了累计 120 的待批准方案，没有执行扩展。

预检产物固定两套 v2 样本、原定义/Prompt 和 `deepseek-v4-flash` 配置，
计划 16 段对话、24 个用户轮次；完整运行最多 56 次请求，另预留最多 6 次定向诊断，
合计新增最多 62 次。原累计上限未改动，本轮真实请求新增 0。

### 验证与交付

- 改动前完整基线 516 项通过（7.284 秒）。
- 新增 `tests/test_runtime_stability.py` 的 7 项通过（0.058 秒），原测试文件未改动。
  覆盖多种响应层的取证/实际拒绝一致性、Unicode 端到端保存、token 不重复、已保存 JSON 故障离线重现，
  以及预算不隐式提高、显式扩展保留请求、错误扩展不修改记录和命令必须使用已有账本。
- 完整离线回归 **523 项通过（7.321 秒）**，失败/错误/跳过均为 0。
- 公开/包内定义 Schema、pip check、git diff --check 通过。定义 Schema 和依赖未变化。
- 更新诊断、实验、在线验收报告和 TEST_REPORT。实际日志与具体待运行参数位于
  [.verification/runtime-stability-20261122](../.verification/runtime-stability-20261122/verification.json)。
- 未运行新的在线固定复测、Python 3.10/Windows 或新 wheel 源码外验收；未提交/推送。

下一步在用户明确批准新增累计额度后，在同一账本记录批准、读取指定本机凭据并执行预检绑定的固定在线复测。
若再次失败，依据新保存的实际分类及生成内容定位、增加针对性回归和修复；不能以本轮离线通过冒充真实稳定性通过。

## 2026-11-22 · 第 1 项续：在线取证与严格动作通道候选

**状态：用户已批准的累计 120 次额度用完；已完成真实故障重现和严格通道离线实现，新通道在线复验待新增额度批准。**

用户提供本机凭据文件，并明确批准原账本累计上限 60→120。已在原账本保存批准引用，
请求序号从 59 连续追加到 120，没有重置 probe 或删除失败。
初次输出目录 basename 与历史批次重复，被现有注册检查在发送前拦截（0 请求），
随后使用唯一名称，保留全部启动与失败批次。

### 实际在线发现

- stability-fixed-01：30 次请求，21/24 计划轮次完成。实际请求 71 返回合法 JSON，
  但 reply 携带 recipient:null，触发 action_schema/invalid_action；依赖的两轮没有继续请求。
- 补充明确 reply/delegate 互斥字段的 ACTION_PROTOCOL，严格解析器继续拒绝 recipient:null。
  离线回归增至 524 项；保存前后协议文本、代码哈希及独立策略，不覆盖首批结果。
- stability-fixed-02：剩余 32 次请求，19/24 计划轮次完成，22/24 轮已尝试。
  三次实际 HTTP 200 / content_json/invalid_json 已保留响应与偏移：两次未转义换行，一次 JSON 后追加正文。
  额外合法委托占用额度，预算耗尽后剩余正常工作未启动。该批不通过，未与其他批合并成功率。
- 历史 69 个非账本制品哈希一致，原账本按授权追加；2026-11-19 原三次响应未保存，根因依然无法还原。

### 针对实际证据的实现

- 新增 conversation/deepseek_actions.py：StrictDeepSeekActionClient 使用 DeepSeek 官方 beta strict 函数输出。
  emit_action 仅承载原 reply/delegate，不执行外部工具，不新增调度动作。
  参数从原 action_schema 投影，远端使用封闭对象、全部必填字段及原接收方枚举；
  本地继续执行完整动作结构及 Runtime 权限校验。
- open_provider(..., action_output="json_object") 新增可选 strict_tools；默认模式、AgentPair/ReAct 保持。
  严格通道拒绝无效 JSON、附加正文、多函数、错误函数、非法字段或越权，不自动重试、修补或回退。
- CLI chat/run/evaluate --live 可显式设置 AGENT_HARNESS_DEEPSEEK_ACTION_OUTPUT=strict_tools。
  独立在线验收和策略 prepare 增加 --action-output strict_tools，将模式、beta 端点和生成参数纳入配置哈希。
  原 JSON-mode 策略不能当作严格通道的新注册。
- 取证支持 strict_tools，protocol.content_encoding=function_arguments，保存原生成参数字符串及实际 adapter_failure，
  不保存请求头、凭据或 reasoning_content。API 依据见官方文档 https://api-docs.deepseek.com/guides/tool_calls/ 。
- 保存 strict-policy.json 与 strict-plan.json：准备先单次通道检查，再跑完整两套各两次。
  待批准方案为累计 180（新增最多 60），固定完整最多 56 次，定向检查最多 4 次。
  新额度未批准时不执行命令，不将普通模式失败结果标为严格通道通过。

### 验证

新增严格通道测试 9 项通过（0.082 秒）；本轮累计新增测试 17 项，最终完整回归 **533 项通过（7.432 秒）**，
原 516 项测试文件与断言保留。覆盖严格请求、投影、换行内容、各类拒绝、权限不绕过、用量及账本、CLI 实际配置和策略隔离。
公开/包内 Schema、Python 3.10 语法和 git diff --check 通过，依赖与定义 Schema 未变化。
日志和两批真实在线产物见 .verification/runtime-stability-20261122。
未执行严格通道在线请求、真实 Python 3.10/Windows 或新 wheel 源码外验收；未提交/推送。

## 2026-11-22 · 第 1 项续：显式有界协议恢复

**状态：恢复实现与离线回归完成；完整在线复验尚未执行，不标记第 1 项完成。**

用户批准原账本累计上限 120→180。严格通道单次检查 1 次通过，但完整 strict-fixed-03
实际 41 次请求、19/24 计划轮次完成、4 次协议拒绝，证据含多余 request_id/recipient:null 及重复键。
严格标志不能单独保证供应商遵守协议；失败批次保留，不用单次成功替代完整验收。
当前累计 162/180，本任务新增 104 次真实请求，原 69 个非账本制品及旧账本前 58 条保持。

新增 ConversationRuntime(..., protocol_retries: int = 0)，范围 0–3，默认行为保持。
只恢复 content_json/action_schema 拒绝且当前没有执行动作的输出；权限、HTTP、网络、超时等不重试。
每次新尝试单独生成 call_id，保留 failed AgentCall、模型用量和 agent_failed 事件，previous_call_id 连接同帧。
原每轮次数、期限、深度与整批 HTTP 上限不重置；完成协作者结果不重放。
AgentCallInput 增加默认空 protocol_feedback 和默认 false 的 reply_only，恢复模式为父帧返回预留调用；
必要预算不足以完成新委托时只提供 reply。旧模式和原 AgentSpec/TeamSpec Schema 不变。

evaluate_conversation 新增 protocol_retries=0；ModelProfiles/CLI 用显式环境变量
AGENT_HARNESS_PROTOCOL_RETRIES=0..3。独立策略/验收增加 --protocol-retries，绑定配置哈希；
报告 protocol_recovery 公开 rejected_attempts、recovered_turns、unrecovered_turns。
另增加 --max-batch-calls 与 --fail-fast，跨套件共享整批预算，并在失败保存后停止不可通过的固定运行。
不接受删除未知字段或宽松 JSON 解析来取得通过，不把失败正文回填成系统指令。

新增恢复边界测试 13 项通过（0.225 秒），覆盖默认关闭、独立追踪/计数、双预算、父帧预留、
子调用不重放、截止时间、取消、SQLite、排除不可重试错误、报告透明、失败即停及跨套件整批上限。
最终完整回归 **546 项通过（7.658 秒）**，本任务累计新增 30 项，旧测试保留。
公开/包内 Schema、Python 3.10 语法、依赖和 diff 检查通过；未构建发行物或提交/推送。

新策略 recovery-policy.json 使用原 DeepSeek JSON 通道、原定义和原模型参数，显式启用最多 3 次协议恢复。
准备 16 段/24 轮固定复验，至少 32 次请求；每套件最多 20 次，但全部套件/重复共享 56 次总模型调用上限。
当前余额 18 次不足，待用户批准累计 220（增加 40 次额度），从当前最多再使用 58 次，含最多 2 次定向检查。

## 2026-11-22 · 第 1 项最终：固定运行稳定性验收通过

**状态：第 1 项工程修复与本轮预注册运行稳定性验收完成。第 2 项整体内容/语义质量不在本次完成范围内。**

用户明确批准原累计上限180→220后，在原账本记录批准引用，未重置计数或重复 probe。
保存 recovery-policy.json 与全部运行源码哈希，校验绑定原两套v2样本、原定义、原模型和参数；
显式 protocol_retries=3，仍使用原 JSON 通道。每套件上限20，全部套件与重复共享56次模型调用上限，
任意不可恢复失败先保存进度再停止；原每轮8次/30秒/深度上限保持。

实际 recovery-fixed-04 批次退出0，**16/16段、24/24轮完成并通过全部机械检查**，
34次真实请求均HTTP200且动作获接受；5条合法委托，未启动/跳过/失败轮次均0。
本批 rejected_attempts=0、recovered_turns=0、unrecovered_turns=0，未实际触发协议重试；
恢复边界由13项离线测试验证，不能把这一有限固定批次当作任意任务的可靠性估计。
轮次p50=2.366秒、p95=10.840秒、最大11.633秒，均未超过原30秒上限。
34次用量均为供应商实际报告，input=36855、output=11362、total=48217；
请求模型deepseek-v4-flash，实际返回标识deepseek-flash，二者分别保存。

运行稳定性子项判定通过：预注册/配置、完整覆盖、转录、call_id/实际请求/用量、源码一致性、
每轮及整批预算、原账本前58条和旧69个非账本制品、probe不重复均核对通过。
原账本最终**196/220**，本任务新增138次真实请求，剩24次不再消耗。所有失败批次继续保留。
最终离线回归546项通过（7.658秒），旧516项保留，本任务新增30项。
公开/包内Schema、pip check、Python3.10语法、git diff --check通过，凭据扫描无匹配。

整体正式判定仍formal_demo_ready=false：1项分数检查因引用/纠错语境保持not_evaluated，
六维独立语义评审未填写；没有放宽门槛、删除检查或伪造评分。第1项的运行通过不等于整体质量通过。
2026-11-19原三次响应仍缺失，无法追溯还原；本轮有证据的故障已保存具体拒绝分类和生成内容。

最终产物为 .verification/runtime-stability-20261122/recovery-fixed-04/runtime-stability-decision.json
及同批formal-quality-decision.json、results/transcripts/provider-responses；总览见本轮verification.json。
README、运行时/诊断/CLI/实验验收说明、LIVE_ACCEPTANCE_REPORT和TEST_REPORT已更新。
未重新构建发行物、运行实际Python3.10/Windows、提交或推送；未自动开始第2项。

## 2026-11-22 · 第2项：显式交付门与审核闭环

**状态：工程实现与离线测试完成，小范围真实通过路径已验证；完整固定质量验收待新增额度批准。**

用户明确要求完成差距第2项。保留第1项和所有旧接口行为，只增加最终交付前的内容检查与有限修订，
没有新增业务工具、Web、并行调度、长期记忆或领域角色分支。

TeamSpec/ResolvedTeamSpec新增可选DeliverySpec(reviewer_agent, instruction, max_revisions=1, fraction_equalities=False)。
审核角色必须已注册、不同于入口且context.history=user_visible。策略纳入编译快照和定义哈希，恢复继续执行。
未启用时序列化省略None以保留原hash，Schema新增字段已从同一模型生成公开及包内资源。
旧AgentPair/ReAct不变，普通名为reviewer/checker的角色不自动拥有交付权。

AgentRunner.review使用独立结构化协议检查知识、约束和任务完成；精确候选编号及引用片段均验证。
模型输入副本和权威输入分离，任意客户端修改不能变更审核依据；Runtime再次独立校验返回对象。
ConversationRuntime.respond增加content_checks=()，只在显式交付策略中接受，宿主expected值不进入模型输入。
确定性failed或unknown先阻断，独立allow不能覆盖。允许最多0–2次内容修订，反馈作为数据，修订阶段只允许reply。
所有生成、独立审核和协议恢复均有独立call_id，计入原共享次数/期限，已完成咨询不重放。
预算不足、审核拒绝、来源错误、超时、取消或模型失败均不交付草稿。

AgentCall新增purpose/candidate_call_id/review；Turn新增content_requirements/delivery_checks，
公开TurnResult不含草稿/审核反馈。计算结果、候选哈希、独立审核和最终文本在两种Store写入时验证，
SQLite读取重验来源，旧记录缺字段可读，无需数据库迁移。/retry保留失败请求的宿主检查。
元数据事件新增候选/审核阶段和决策，普通日志不包含草稿/反馈正文。

Evaluation支持明确的review离线脚本及实际审核计数；新policy绑定delivery配置，独立验收重算门控来源和原检查要求，
删除delivery记录或requirements不能通过。预算预检计入每轮独立审核，严格动作专用客户端缺少审核能力时生成前拒绝。
新增health-quality/learning-quality包，原包保持；各离线样本覆盖通过、修订、耗尽、独立拒绝，四种均实际通过。

改动前546项通过；新增23项通过，完整回归569项通过（9.371秒）。
原569中的旧546测试文件及断言保留；原两套定义hash仍为第1项的hash。
在原220次上限内进行delivery-smoke-01：两套各simple1次，4次真实请求，2个最终回复各经独立审核通过。
该批是诊断，不视为完整质量复测。当前原账本200/220，完整新固定两套各2次最低56次，剩20不足。
完整策略quality-policy.json已准备，拟申请累计400，从当前最多200次，固定最多两批各96次，定向最多8次。
新质量完整批次和独立六维评审尚未运行，不宣称第2项已完成，也不伪造人工确认。

相关文档、Schema和README已同步；产物位于.verification/delivery-quality-20261122。
尚未提交/推送或进入其他差距项。

## 2026-11-22 · 第2项在线发现与修正

当前完整回归575项通过（8.554秒），新增总计29项。两批固定分别22、24次，未判定通过。
第一批实际发现两条建议输出成三条且审核误放行，主动停止并保存 independent-observed-failure.json；
新增NumberedItemsCheck，由宿主明确声明expected数量；不向模型给出oracle，混合/重复编号等未知情况不放行。
第二批学习history出现正确等式与引号说明同一行，原保守检查保持unknown；修订原样返回仍阻断，按失败即停。
新增按检查种类的静态修订指引，让模型明确知道如何消除歧义，而不是放宽原检查。新回归复现同一语境并验证修订后才审核交付。
第三个诊断批delivery-diagnostic-02用8次请求完成学习history全部3轮，独立审核3次通过，没有协议拒绝。
原账本累计254/400；原授权两批和定向8次均已用，等待批准在同一总上限内增加一批最多96次固定验收。
不将定向通过算作完整质量验收，不复制运行时三项评审作为正式六维评分。

## 2026-11-22 · 第2项终态：用户停止在线复验，保留未通过

用户明确选择“停止在线复验，保留当前未通过结论”。最终原账本268/400，本项从196新增72次，剩余132次不使用。
额外授权的delivery-fixed-03用14次调用、4/24计划轮完成后失败：第三天实际安排9分钟，却把9写成时间上限；
用户原上限仍10分钟。两份相同候选均被计算门拦住，无最终回复；最后正式判定formal_demo_ready=false。
当前补强上限与活动时长区分，新增对应回归，完整576项通过（8.303秒）；源码目录外独立安装576项也通过。
最新上限修正只经离线验证，未做后续完整在线复验。三个固定批次22/24/14次分别独立保留，首批数量审核漏检不被后续阻断结果覆盖。
工程实现包括显式DeliverySpec、计算检查、独立审核及来源绑定、有界修订/拒绝、共享预算、存储验证、默认日志正文隔离、两套quality示例。
旧普通包哈希、原检查及全部旧测试保留；不把该工程完成宣称为第2项完整质量验收完成，不伪造六维评分或人工确认。
未提交或推送，在线调用已停止。
