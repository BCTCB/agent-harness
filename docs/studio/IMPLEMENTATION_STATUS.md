# Studio 实施事实记录

## 2026-12-14 · P0 契约与基线

**状态：P0.1 / P0.2 / P0.3 已完成。** 本次仅实施 P0，没有开始 P1，也没有连接模型或数据库。配置解析通过不代表图可编译、任务运行成功或内容质量验收通过。

### 基线与依赖（P0.1）

- 开始前读取 P0、通用约束、主方案、两个正式示例、演示核心／工具目录／必要交互、现有供应商／定义／审核代码和包配置。工作区及父目录未发现适用 AGENTS.md；此前没有 Studio 实施状态文件。
- 已有大量未提交修改与未跟踪文件，包含此前目录重组、历史报告、定义模块和 studio-demo。本次保留这些内容，不提交、不推送、不清理历史制品。初始状态与 68 个受保护文件的 SHA-256 记录在 `.verification/studio/P0/baseline.json`。
- 开始时实际运行原 Python 离线测试：**576 通过**，12.889 秒；演示核心测试：**40 通过**。不沿用历史数量作为当前通过证明，也不将两套结果相加宣称正式平台通过。
- 实际环境：macOS arm64、Python **3.13.1**、Pydantic **2.14.3**、httpx **0.28.1**、langfuse **4.18.0**。Python 核心兼容目标继续是 **>=3.10**；新增文件通过 Python 3.10 语法解析，未在 Python 3.10 解释器运行测试。
- 新增可选依赖组 `workflow`：**jsonschema==4.26.0**，已安装并运行校验。该版本元数据要求 Python >=3.10，见 [PyPI](https://pypi.org/project/jsonschema/4.26.0/)。原核心依赖不变，核心库不强制安装数据库或网页依赖。
- P2 数据库基线锁定 **PostgreSQL 17.12**（小版本，非浮动 `17` 镜像），官方发布日期为 2026-11-12，见[官方发布说明](https://www.postgresql.org/docs/17/release-17-12.html)。目标仍为独立 `agent_harness_studio` 数据库、`studio` Schema。
- `studio` 可选依赖组预先固定 **psycopg[binary]==3.3.10** 与 **psycopg-pool==3.3.4**，用于后续异步连接和有界连接池。这两个稳定发布版本的元数据均要求 Python >=3.10，见 [Psycopg 3.3.10](https://pypi.org/project/psycopg/3.3.10/) 和 [psycopg-pool 3.3.4](https://pypi.org/project/psycopg-pool/3.3.4/)。P0 未安装驱动、启动服务或建立连接；**实际数据库服务版本未知，组合运行兼容性尚未验证**。P2 必须在真实独立 PostgreSQL 测试库验证，不以 SQLite 替代。
- 首次安装 jsonschema 因受限网络的 DNS 解析失败；开放网络的依赖下载成功，`pip check` 未发现依赖冲突。未读取或使用模型密钥，真实模型请求为 0。

### 代码、接口和契约（P0.2 / P0.3）

新增 `src/agent_harness/workflow/`：

| 模块 | 实际交付 |
| --- | --- |
| `_base.py`、`specs.py` | 独立严格类型：RoleSpec、AppConfigSpec、五类 NodeSpec、生成／审核子联合、分支、候选槽位、修订区域、检查声明、工具绑定／目录、执行策略、布局与交换文件 |
| `schema_types.py` | 封闭对象、有限数组、基础标量、枚举和范围的 Schema 子集；深度／必需字段／默认值／枚举语义校验；标准实例校验 |
| `validation.py` | 配置与完整文件解析入口、2 MiB JSON 导入边界、名称／基础字段引用、工具版本／模式／授权与参数检查 |
| `errors.py` | WorkflowIssue 与 WorkflowValidationError；JSON Pointer 字段位置及 node_id / edge_id |
| `catalog.py`、`schemas/builtin-tools.catalog.json` | 服务端固定版本目录元数据；question_bank 仅 simulate，sum_minutes / text_stats 声明 simulate/live；尚无 handler |
| `export_schemas.py`、包内 `schemas/*.schema.json` | 可复现生成／只读检查四份前后端共享 JSON Schema，并支持安装包资源检查 |
| `__init__.py` | 显式导出的工作流公共类型与解析接口；原顶层导出和旧命名空间不变 |

新增仓库根四份 Schema：`workflow-app.schema.json`、`workflow-config.schema.json`、`workflow-tool-catalog.schema.json`、`workflow-error.schema.json`。

`pyproject.toml` 仅增补可选依赖与 workflow 包资源声明；`MANIFEST.in` 增补 docs 中的 JSON，使源码包包含契约示例。原 AgentSpec / TeamSpec、其根与包内 Schema、原 Python 业务源码和 studio-demo 逻辑均未改动；68 个基线受保护文件最终哈希全部一致。

保留学习和工具节点两个原示例，新增 `docs/studio/examples/custom-role.workflow.json`，验证角色和任务不依赖模板名称。工具参数引用沿用示例中的直接 `source=input/node/revision` 形状，固定值为 `source=literal`；首次解析曾发现实现额外包装引用与示例不一致，已修正实现，原示例无需改写。数组字段投影补充显式 `projection={kind:array_field,path:[...]}`，不使用表达式。目录 questions 增加 maxItems=5，与原工具 limit 上限一致，满足正式有限数组契约。

使用说明、字段含义、生成命令及边界见 [WORKFLOW_CONTRACTS.md](WORKFLOW_CONTRACTS.md)。主要入口为：

```python
from pathlib import Path
from agent_harness.workflow import builtin_tool_catalog, load_workflow_app

app = load_workflow_app(
    Path("docs/studio/examples/learning.workflow.json").read_text(encoding="utf-8"),
    catalog=builtin_tool_catalog(),
)
config = app.application.config
```

此入口只解析与校验配置，不调用模型、工具或数据库。Pydantic 的 model_validate 只做类型／结构解析，正式接入使用 parse_config / parse_workflow_app / load_workflow_app，以覆盖本阶段的语义检查。

### 实际检查

| 命令／操作 | 结果与证据 |
| --- | --- |
| `.venv/bin/python -m unittest discover -s tests`（改动前） | 576 通过；`baseline-python.log` |
| `npm --prefix studio-demo test`（改动前） | 40 通过；`baseline-demo.log` |
| `.venv/bin/python -m unittest discover -s tests -p test_workflow_contracts.py` | 新增 23 项通过；`contracts-tests.log` |
| `.venv/bin/python -m unittest discover -s tests`（改动后） | 599 通过，13.786 秒；`full-python.log` |
| `python -m agent_harness.workflow.export_schemas --check` / `--check-packaged` | 四份仓库与包内 Schema 均与类型源一致 |
| `python -m agent_harness.conversation.definitions.export_schemas --check` / `--check-packaged` | 原两份 Schema 继续一致 |
| `Draft202012Validator` 验证配置 Schema、三个示例及往返导出 | 全部通过；标准实例验证也拒绝额外字段、错误类型、缺失必需值 |
| `.venv/bin/python -m build --no-isolation --outdir .verification/studio/P0/dist` | wheel / sdist 构建通过；`build.log` |
| 从 wheel 路径以隔离模式导入，读取目录与四份 Schema，解析三个示例；检查源码包示例 | 通过，确认未从源码工作区导入；`artifacts-check.log` |
| Python 3.10 AST 语法解析、`pip check`、`git diff --check`、受保护文件 SHA-256 比较 | 均通过；未声称 Python 3.10 运行时已验证 |

新增检查覆盖缺失字段、未知节点类型、非法引用结构／字段／索引／投影、未知工具版本、空缺或重复授权、停用工具、mock-only 模式预检、参数缺失／额外字段／类型／范围、禁止覆盖工具结果 Schema、不支持／递归／过深 Schema、错误预算、布局隔离及配置导入边界。证据均在 `.verification/studio/P0/`，汇总为 `results.json`。

### 限制与下一阶段依赖

- **P1**：尚无 compiler、executor、runtime；未验证普通图无环、唯一入口、可达性、出口完整性、全部入路的数据可用性、嵌套引用类型兼容、修订区域重叠／绕过。当前只检查声明存在、基础字段路径与工具参数根类型，不把解析结果当作执行计划。
- **P1 / P4**：有限投影只声明形状与来源字段；实际数组元素、具体 execution_id 绑定、候选槽位生命周期、预算原子预留、工具实际授权／执行／超时均未实现。反馈槽位的完整形状与平台审核结果的完整证据适配留给 P4；平台审核节点目前只固定 verdict / feedback 的字段引用。
- **P4**：sum_lte 仅是类型声明，未执行程序检查或独立审核；原 ReviewVerdict 保留，不曾伪造审核调用、批准或交付凭据。
- **P2**：没有 Studio API、PostgreSQL 服务、迁移或连接池；固定版本组合需在 Python 3.10 和真实 PostgreSQL 环境验证。没有 SQLite 替代实现。
- **P3 及后续**：没有正式 studio-web，也未把演示页面切换到新格式。当前 JSON Schema 可供前端使用，但完整正式 UI 接入未验证。
- 本轮默认离线；真实模型能力、真实工具 handler、正式浏览器流程与内容质量均未验证。仅构建／核对 P0 资源，不作为完整平台发布验收。

下一任务为用户授权的 P1，直接复用本阶段解析入口、类型、目录和错误结构。本次未自动进入下一阶段。

## 2026-12-14 · P1 工作流执行内核

**状态：P1.1 / P1.2 / P1.3 已完成。** 用户链接中的 `P1-contracts-and-baseline.md` 不存在；结合前序 P0 完成记录与目录中唯一的 P1 阶段文件，本轮按 `vibe-coding/P1-workflow-runtime.md` 执行。没有进入 P2，没有开发网页／数据库，也没有发起真实模型请求。

### 基线与范围

- 重新读取通用约束、P1 指令、主方案第 7–10 节、P0 事实记录及实际类型、模型接口、供应商参数与用量捕获、工具公开接口、演示映射／路由与必要前端材料。
- 重新运行开始时离线基线：**599 项通过**，14.025 秒；记录在 `.verification/studio/P1/baseline-python.log`。初始工作区、依赖和文件哈希另存 `baseline.json`，保留此前全部未提交修改与制品。
- 当前仍是 Python 3.13.1、Pydantic 2.14.3、jsonschema 4.26.0、httpx 0.28.1、langfuse 4.18.0；没有新增依赖。继续保持 Python >=3.10 目标，实际只验证当前解释器及新增代码的 3.10 语法。

### 代码和公共接口

| 模块 | 实际交付 |
| --- | --- |
| `workflow/compiler.py` | compile_workflow、CompiledWorkflow、ModelProfileBinding；图校验、所有入路前序关系、Schema 目录、不可变快照与 SHA-256 语义哈希 |
| `workflow/references.py` | 必需字段／有限索引／投影的类型推导，工具参数嵌套类型包含检查，运行内具体 execution 的数据解析 |
| `workflow/models.py` | RunRecord、RunResult、NodeExecution、ModelAttempt、ToolExecution；ResultStore 协议、显式 MemoryResultStore、任务预算和必需保存边界 |
| `workflow/executor.py` | WorkflowModelBinding、WorkflowNodeExecutor；公共 LLMClient.generate 调用、严格 JSON／Schema 校验、tool_calls / final 循环、显式有限格式恢复与用量捕获 |
| `workflow/tools.py` | WorkflowToolRegistry、builtin_tool_registry、统一 ToolRunner；版本与模式、可信权限、共享工具预算、参数／结果校验、实际纯函数与 mock-only 题库 |
| `workflow/runtime.py` | WorkflowRuntime；开始输入验证、串行连线路由、三出口条件、失败／成功结束、期限、取消传播和执行记录 |
| `examples/workflow_demo.py` | 受控模型夹具下的题库 ToolNode → Agent → 实际求和 → 结构化结果，保留两类来源证据 |
| `tests/test_workflow_runtime.py` | 32 项新增行为检查；没有修改旧测试断言 |

新增接口由 `agent_harness.workflow` 显式导出。P0 类型、两个原示例与四份生成 Schema 不变；原 AgentSpec / TeamSpec、顶层公开导入、CLI、旧工具／ReAct、供应商和对话运行逻辑均未修改。P0 的 `schema_types.validate_instance` 增加严格有限 JSON 值检查，修复标准 JSON Schema 单独验证时可能接受 Python 非有限数字／非 JSON 输入的入口缺口；配置格式本身不变。

编译规则覆盖唯一开始入口、普通 next 出口、条件三出口、结束无后继、可达性、普通图无环和每条入路的引用可用性。可选字段不能当成必有值，数组索引必须小于 minItems；工具参数检查嵌套对象、数组元素及范围，不只比较根类型。普通条件不匹配走 revise，值为 reject 走 reject，相等走 pass；revise 在 P1 是向前分支，没有实现反馈循环。

计划保存不可变 JSON 字符串和元组，读取 config / catalog / node_schemas 返回独立副本。哈希纳入角色、映射、连线、输出 Schema、权限与工具版本描述、模型描述、预算及编译器版本；布局从不进入执行配置。模型描述由宿主提供，运行时要求与计划一致；真实供应商档案的自动构建和实际参数核实留给 P2，P1 仅验证受控绑定。

所有模型／工具尝试先预留并确认记录保存，再发起调用；失败额度不返还。工具预算跨 ToolNode 与 Agent 循环共享，每条超额请求记录 charged=false，批量请求的后续拒绝也保留。工具节点失败终止；内部工具错误作为明确失败观察返回，没有工具自动重试。节点输出始终通过原声明的 Schema 验证，不用旧 reply/delegate 或 ReAct 最终文本冒充结果。

工具均复用公开 Tool.execute 与 ToolModel。纯函数 sum_minutes / text_stats 实际计算；question_bank 返回显式模拟来源，仅支持 simulate。可信 node_id / role_id 由宿主绑定，参数中的伪造身份不能提升权限。调用记录包含 run_id、execution_id、版本、实际 actor、参数／结果／错误、时间、mode 和计次状态。错误保留公开 Tool 的真实分类，沿用旧接口不暴露任意 handler 异常文本的行为。

### 可运行步骤和实际检查

安装 `.[workflow]` 后运行：

```sh
python examples/workflow_demo.py
```

本轮实际示例结果为 completed，路径 start → bank → generate → success；2 次受控模型尝试、1 个 Agent 步骤、2 次工具调用，实际求和为 15。完整结果和两类工具记录在 `.verification/studio/P1/offline-demo.json`。该示例没有独立审核，不作为内容质量验收。

公共库调用与存储适配说明见 [WORKFLOW_RUNTIME.md](WORKFLOW_RUNTIME.md)。

| 检查 | 实际结果 |
| --- | --- |
| `.venv/bin/python -W error::RuntimeWarning -m unittest discover -s tests -p 'test_workflow*.py'` | 55 项通过（P0 23 + P1 32）；`workflow-tests.log` |
| `.venv/bin/python -W error::RuntimeWarning -m unittest discover -s tests` | 631 项通过；`full-python.log` |
| `npm --prefix studio-demo test` | 原独立演示核心 40 项通过；`demo-tests.log` |
| 新旧 Schema 的 `--check` / `--check-packaged` | 四份工作流与两份旧定义的根／包内资源均与类型源一致 |
| Python 3.10 AST 语法、`git diff --check`、保护文件哈希比较 | 通过；既有文件只调整 workflow 的公共导出和实例入口验证，旧源码、Schema 与演示逻辑保持原哈希 |
| `.venv/bin/python -m build --no-isolation --outdir .verification/studio/P1/dist` | wheel / sdist 构建通过；`build.log` |
| 隔离模式直接从 wheel 导入，编译／执行自定义角色、实际 text_stats 并确认终态保存；源码包例子／测试／文档检查 | 全部通过，确认模块来自 wheel；`artifacts-check.log` |

验证实际直线、自定义文本、结构化输出、三出口和改变连线／映射后的路径与结果变化；验证工具节点查题库后 Agent 使用实际结果并求和、单独内部授权、关闭节点、停用绑定、未授权但已绑定工具、伪造身份、参数／结果错误、工具失败／超时、模型与工具预算独立并共享、逐条拒绝记录、JSON／Schema 错误、显式格式恢复、上下文与任务期限、跨运行隔离和取消。

保存故障检查确认：模型／工具预留保存失败时不调用外部客户端或 handler；最终保存失败抛 WorkflowPersistenceError，不返回 completed，也不切换存储。接受结果时复核期限，即使注入的客户端吞掉取消并迟到返回，也不作为成功结果接收；预留记录保存耗尽期限后不启动模型。

具体失败证据在 `failure-scenarios.json`：非法 JSON、任务期限、ToolNode 与 Agent 共享工具预算耗尽的失败运行，以及普通循环／审核修订配置的编译拒绝。每个失败运行的最终 output 都为 null，保留原执行和尝试记录。失败是主动验证的预期行为，没有删除失败记录或放宽断言。全部证据均位于 `.verification/studio/P1/`，汇总见 `results.json`。

### 限制与接续

- **P4**：审核节点、修订区域、revision 槽位、feedback 边与 require_approval 尚不能执行；编译明确报告 unsupported_revision / unsupported_review / unsupported_approval，保留 P0 契约和修订目标。没有程序检查、独立审核、批准凭据、修订区域结构校验或精确候选交付闭环。
- **P2**：尚无 Studio API、PostgreSQL、迁移、版本／快照持久化或真实供应商档案工厂。ResultStore 是必需的注入边界；MemoryResultStore 仅为显式离线接收器，不代表数据库实现。持久化累计费用账户、SQL 原子事务和服务重启恢复没有验证。
- **P5**：当前任务内预算锁与串行执行已生效；服务容量、HTTP 幂等、取消／完成竞争、重启恢复及跨任务累计额度尚未实现。结果保存由宿主确认，不承诺在存储无响应时提供数据库级恢复。
- 只读同步 handler 通过原 Tool 的线程机制执行，超时不强杀 Python 线程；迟到结果不会被接受。异步超时与取消路径已测试，未引入任意副作用工具或外部执行入口。
- Python 3.10 实际运行、真实模型、真实数据库、正式前端与内容质量仍未验证；无真实网络调用。受控示例不证明供应商满足 Schema 或任务答案正确。

下一阶段为用户授权的 P2，复用编译计划、执行记录和 ResultStore 实现服务与 PostgreSQL 接入。本次未自动进入下一阶段。
