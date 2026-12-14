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

## 2026-12-14 · P2 服务与持久化

**状态：P2.1 / P2.2 / P2.3 已完成，真实 PostgreSQL 与 HTTP 集成验证已执行。** 按用户授权，验证完成后提交并上传既有 GitHub 仓库。没有进入 P3，没有调用真实模型，也没有将独立演示改接服务端。

### 基线与版本

- 开始时 main 为 `8109262`，工作区干净；重新运行原 Python 基线 **631 项通过**（12.878 秒）。读取通用约束、P2、主方案、P0/P1 实际类型和执行／保存接口、供应商及演示版本交互。
- 本机只有 PostgreSQL 15.19，且没有运行中的数据库服务。没有使用 15 冒充 17 验收，也未改动其数据。临时目录下载官方 PostgreSQL **17.12**，源码包 SHA-256 `9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55` 与官方校验文件一致；源码构建、启动隔离实例，使用独立 `agent_harness_studio_test` 数据库和 studio Schema。
- 实际组合：Python **3.13.1**、FastAPI **0.162.5**、Uvicorn **0.54.0**、Starlette **1.7.0**、psycopg／psycopg-binary **3.3.10**、psycopg-pool **3.3.4**。固定于 studio extra，核心依赖不变。初次自动安装的 Starlette 1.10.0 仅支持 >=3.11，发现后固定为仍声明 >=3.10 的 1.7.0；最终服务依赖均声明支持 >=3.10。实际 3.10 解释器未运行，仅验证语法。
- 原会话 SQLite 文件保持原 SHA-256，新服务不调用旧 SQLiteSessionStore。连接 URL 只来自服务端环境，不进入应用或快照。临时数据库、原会话和验证目录不新增上传 GitHub。

### 代码与公共接口

| 模块 | 实际交付 |
| --- | --- |
| `studio/storage.py`、`migrations/001_platform.sql` | PostgreSQL 17 检查、异步有界池、事务借还、显式版本／校验和迁移、迁移锁、专用会话调度器锁、任务内事件序号 |
| `studio/applications.py` | 应用创建／查询／复制／逻辑删除、带编辑号草稿、独立布局、不可变正式版本和条件恢复草稿 |
| `studio/result_store.py` | PostgresResultStore，持久化节点／模型／工具证据、短事务条件预算预留、计数与终态来源核对 |
| `studio/jobs.py` | 来源冻结、唯一约束／ON CONFLICT 幂等、基础容量、预览快照、真实 P1 执行、锁丢失监测、启动中断核对与查询 |
| `studio/profiles.py`、`fixtures.py` | 共享 httpx／供应商客户端生命周期、脱敏档案与明确的服务端受控夹具 |
| `studio/contracts.py`、`app.py` | 严格请求、本机 Host／同源 Origin／2 MiB 边界、字段级错误、应用／版本／任务／工具目录／证据 API 与 OpenAPI |
| `studio/__main__.py` | `python -m agent_harness.studio migrate/serve`，新增独立 agent-harness-studio 命令，原 CLI 不变 |
| `deploy/compose.yaml`、`.env.example` | PostgreSQL 17.12、本机端口、持久化卷及纯占位环境字段 |
| `examples/studio_api_demo.py` | 真实 HTTP 创建应用、冻结版本、执行工具节点示例，查询两类工具及事件 |
| `tests/test_studio_service.py` | 20 项契约及真实 HTTP／PostgreSQL 检查 |

使用步骤与实际请求见 [SERVICE_AND_STORAGE.md](SERVICE_AND_STORAGE.md)。API 包括 `/api/v1/applications`、草稿／布局／版本／恢复、`POST /runs`、状态／执行／模型／工具证据／快照／事件查询，以及 health / capabilities / schemas / tools / model-profiles。运行服务提供 `/docs` 和 `/openapi.json`。

`WorkflowRuntime.run` 只增补可选关键字 run_id，供宿主绑定已受理任务；不传时保留原行为。P0 正式类型和六份原公共 Schema 不变。FastAPI OpenAPI 不接受原嵌套判别联合的内联 discriminator mapping，HTTP 文档视图使用同一组具体节点的 anyOf；正式 P0 解析继续生效，未删减节点或字段约束。请求错误移除内部联合标签并保留实际节点／连线位置。

草稿保存和版本恢复均携带 edit_version，条件 UPDATE 冲突返回 409；布局使用自己的编辑号。保存版本不调用模型，版本与预览通过数据库触发器禁止修改。任务只接受已存在版本或明确草稿编辑号，来源冻结、accepted 和事件同事务提交。同键相同请求先返回原任务，包括草稿后来变化的情况；同键不同请求返回 409。UNIQUE(application_id,idempotency_key) 与 ON CONFLICT 为最终约束，进程锁仅协调当前单调度器。

两类工具复用同一个 PostgresResultStore。条件预算更新、调用 reserved 记录与事件在一个短事务提交后才执行 handler／模型，网络与 handler 等待期间不持有业务事务。失败额度不退还；超额记录 charged=false。最终输出必须等于已保存的成功结束节点输出。保存失败不返回完成、不重放调用、不换存储；连失败状态也无法保存时保留最后确认状态，等待新归属实例核对 interrupted。

调度器专用连接独立于连接池，锁绑定同一数据库内 studio Schema。取得锁后才核对遗留任务；第二实例未获锁不能恢复第一实例的任务。锁连接丢失后停止受理并取消活动执行，调用预留前再次检查，不自动重新抢锁。必要事件与证据事务提交，序号按任务计数行分配。P2 事件查询为 JSON 轮询，尚未实现 SSE。

### 运行和验证

```sh
python -m pip install -e '.[studio]'
# 先启动 PostgreSQL 17，并在服务端设置 AGENT_HARNESS_DATABASE_URL。
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
# 另一个终端：
python examples/studio_api_demo.py
```

本轮实际使用上述公开入口：健康检查返回 PostgreSQL 17.12 / ready；创建应用 201、冻结版本 201、受理 202，最终 completed，2 次模型夹具尝试、2 次工具调用，实际合计 15，工具来源分别为 node / agent。响应保存在 `.verification/studio/P2/http-demo.json`。服务正常关闭后数据仍在数据库；检查另启新服务核对了原版本与终态。

| 检查 | 实际结果 |
| --- | --- |
| 改动前 Python 全套 | 631 通过；`baseline-tests.log` |
| 独立 PostgreSQL 17.12 + 实际 HTTP 检查 | 20 项通过；`service-tests.log` |
| 设置独立测试库变量后的完整 Python 检查 | 651 项通过、无跳过；`full-tests.log` |
| 原演示核心 | 40 项通过；`demo-tests.log` |
| 六份 Schema 根／包内一致性 | 全部通过；原 Schema 未变 |
| 3.10 语法、依赖冲突、文档链接及差异格式 | 通过；不等于 3.10 实际运行验收 |
| wheel / sdist 构建与新环境独立安装 | 构建通过；从发行包安装 studio extra，651 项通过、无跳过；模块／SQL／Schema 与 RECORD 校验通过，两个命令入口均在安装包中 |

真实数据库检查覆盖 JSONB 往返、草稿／布局冲突、旧版本不变、任务来源冻结、并发 HTTP 同键唯一任务、同键冲突、事务回滚、不可变触发器、两类实际工具记录、共享工具预算拒绝、handler 失败保留、模型／工具预留失败不执行、容量不足、在途应用禁止删除、重启记录保留、未获锁拒绝启动、锁丢失停止受理、遗留任务中断且不补发、迁移校验变化与缺少迁移拒绝自动修复。等待模拟模型时核对没有 idle in transaction 业务连接。

初次 OpenAPI 检查暴露内联判别映射问题，已通过 HTTP 类型视图修复。首次服务检查中，测试辅助函数在不返回行的 UPDATE 后调用 fetchall，阻断了刻意校验故障测试的 finally；已修复辅助查询，显式恢复独立测试库的故障值后重跑。上传边界复查还修复了非法节点 ID 类型导致错误响应构造失败的问题，整数／null／对象 ID 均返回带字段位置的 422，并纳入现有契约检查。失败日志保留为 `service-tests-initial.log`；生产迁移没有增加自动修复。未删除失败记录或放宽断言。

### 限制与接续

- P3 正式页面尚未接入；当前是实际 API，不冒充完整正式画布，studio-demo 行为不变。
- P4 的工作流审核、有限修订、批准凭据和精确候选审核闭环仍明确拒绝执行；旧对话审核兼容保留。
- P5 尚需完整取消／完成竞争、用户主动重试、持久化累计额度、SSE 与真实客户端能力预检；当前基础容量、幂等、任务额度与启动核对不等于完整可靠性验收。
- live 返回 live_not_enabled。虽然已管理共享供应商客户端及脱敏档案，但没有累计预算就不发起真实调用；有密钥也不会自动调用。夹具和固定题库不是线上模型或真实题库查询。
- Docker Compose 已交付，但本轮没有 Docker、未运行容器；实际验证为源码构建 PostgreSQL 17.12。Python 3.10 运行、容器部署、备份恢复和公网安全未验收。
- 不增加 SQLite 替代模式、账号、多租户、分布式队列、任意工具执行入口或浏览器凭据。原始证据位于 `.verification/studio/P2/`，不作为上传源码内容。

独立安装报告保留为 `independent-report.json`，全部检查汇总为 `results.json`。发行验证器同步纳入 SQL 资源、两个命令入口与 studio extra；显式记录缺少测试库时的跳过数量，本轮独立安装设置了真实测试库，未跳过数据库检查。

下一阶段为用户授权的 P3，复用本轮真实 API 与持久化接口。本次只完成 P2 及用户要求的 GitHub 上传。

## 2026-12-14 · P3 正式前端接入

**状态：P3.1 / P3.2 / P3.3 已完成。** 按本轮链接的 `P3-frontend-integration.md` 实施；没有进入 P4。正式工作台使用真实 HTTP 与 PostgreSQL，模型仅为服务端受控夹具，未发起供应商请求。

### 代码和接口

| 单元 | 实际交付 |
| --- | --- |
| P3.1 | 独立 `studio-web/`，保留演示布局、样式、组件库、画布拖拽／平移／缩放和属性面板；原生 ES modules，无框架替换和前端运行依赖 |
| API／状态层 | `src/api/studio-api.js` 统一请求和错误；`src/state/store.js` 管理加载、草稿／布局独立编辑号、串行自动保存、撤销及导航归属；`src/features/model.js` 处理正式配置引用和编辑 |
| P3.2 | 应用新建／导入／导出／复制／重命名／删除，角色复用和授权，输入字段与 Schema，五类节点、端口连线及分支，结构化输入映射，目录启停、工具固定／引用参数，字段错误定位，版本保存／查看比较／选择／恢复 |
| P3.3 | 按正式输入 Schema 生成表单，选择草稿或不可变版本，提交带幂等标识的服务端任务；查询快照、节点、模型、工具与最终结果；独立显示模型尝试、工具次数、Agent 步骤及未知用量 |
| 最小服务补充 | `GET /api/v1/templates` 提供四个正式模板；`PATCH /applications/{id}` 更新名称／说明；应用列表增补节点数、运行数和当前版本号；capabilities 阶段标识更新为 P3 |
| 页面分发 | 服务同源根路径提供正式页面；`scripts/build_studio_web.py` 可复现复制并检查 7 个资源，wheel 包含 static／templates；原 API 路径和数据库迁移不变 |

服务端模板以正式交换格式作为资源，custom-role 明确使用宿主已提供的 `default` 模拟档案；四份原契约示例、六份公共 Schema、`studio-demo` 和旧 Python 接口不变。学习模板保留全部 8 个节点、修订区域、审核引用及批准要求，不删节点绕过限制。平台审核输出固定只读。

自动保存只提交正式 config 或独立 editor_layout。每条保存通道捕获请求时的编辑号和内容，确认后才推进版本；请求期间的新编辑继续保留并随后保存。失败保留页面内容、明确原因和定位，支持手动重试、导出、放弃修改后重读。配置无效时仍可切到工具等编辑面板修复；离开应用或使用草稿前需确认保存成功。恢复版本是明确覆盖操作，可用旧版本修复尚未保存的无效草稿；服务端仍核对编辑号。

加载、正常空态和请求错误分别显示；列表失败不显示旧列表作为本轮读取成功。正式页面不读取 demo 的浏览器存储，不调用 `C.makeRun/C.step`，不提供执行函数或制造结果。只有自动保存防抖和 API 轮询使用计时器。切换来源先清空结果，历史详情一直显示该任务的实际快照、模式和版本。应用／来源／任务 ID 写入 URL，刷新从服务端读取；轮询停止不取消后台任务。

模型夹具选择只在 simulate 模式显示；没有保证通过的真实模式剧情选项。提交未确认时显式保留原请求与幂等标识，手动重试复用它；明确的 4xx 拒绝可修正后重新提交。该基础行为不冒充 P5 的完整恢复与重试能力。

### 使用与实际验证

启动 PostgreSQL 17 后设置服务端 `AGENT_HARNESS_DATABASE_URL`：

```sh
python -m pip install -e '.[studio]'
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
# 打开 http://127.0.0.1:8321/
```

新建「工具节点示例」→ 编辑目录启停、规划师授权、Agent 内部工具开关和题库固定／引用参数 → 校验 → 保存版本 → 使用应用选择草稿或版本 → `tools_learning_v1` 夹具 → 提交并读取实际工具证据。完整步骤、源文件与静态资源维护见 [正式前端指南](../../studio-web/README.md)。

| 检查 | 实际结果 |
| --- | --- |
| 改动前 Python 完整基线 | 651 项通过 |
| Python 完整回归，独立 PostgreSQL 17.12 | 653 项通过，无跳过；包括 22 项服务契约／真实 HTTP 检查 |
| 正式前端 Node.js 测试 | 6 项通过；在途保存后续编辑不丢失、草稿失败不阻塞独立布局、导航晚响应隔离、网络／服务错误、提交幂等标识及 JSONB 引用规范化 |
| 实际 Chrome + 本地正式服务 | 16 项交互检查通过；1600×1050 与 390×844 截图及无横向页面溢出检查 |
| 原独立演示核心 | 40 项通过；全部演示历史文件哈希保持一致 |
| 静态资源与六份 Schema | 源码／安装资源一致、公共／包内 Schema 一致 |
| wheel／sdist 和全新安装环境 | 包含正式页面、模板和源文件；通过资源完整性与独立环境 Python 检查（653 项、无跳过） |
| Python 3.10 语法、依赖与格式 | 新增／修改 Python 文件通过 3.10 语法检查，pip check 与差异格式检查通过；没有 3.10 解释器实际验收 |

浏览器实际覆盖新建应用、添加输入、授权角色复用、端口连线、输入映射、真实指针拖拽、配置／布局编辑号分离、校验定位、保存版本、版本来源运行、切换来源清空结果、版本比较与恢复无效草稿、目录启停、角色授权和 Agent 开关、固定／引用工具参数、刷新配置及终态、列表请求失败、工具失败、保存冲突、桌面／窄屏和完整学习模板拒绝执行。

成功任务确实读取 PostgreSQL 的 completed 记录：模型尝试 2、工具调用 2、Agent 步骤 1；工具 owner 分别为 node 和 agent，固定题库 limit=2，求和实际结果 total=15。失败检查撤销角色的 sum_minutes 授权，受控模型仍请求该工具，服务端记录 permission_denied、实际参数 [5,8,2]、charged=true 和失败终态；页面未制造成功。handler 故障与数据库失败仍由完整 Python／真实 PostgreSQL 检查覆盖，没有为浏览器新增假执行 handler。

浏览器中还发现并修复了：切换应用后来源加载标记残留导致表单无法打开；恢复期间导航可在应用未读完时介入；提交错误只出现在短暂提示中且输入被重绘重置；JSONB 字段顺序和空 projection 使已有引用错误显示为原始 JSON。增加持久错误、表单输入保留、加载期间交互锁定、引用身份比较及对应交互／单元验证。测试脚本另修正 SVG 点击方法和刷新等待条件，没有弱化服务端编译约束。失败／复测日志与最终报告保留在 `.verification/studio/P3/`，最终展示截图另复制到 `studio-web/`。

### 限制与下一阶段

- 审核／有限修订／批准交付执行依赖 P4；完整模板可以查看和编辑声明，运行仍由服务端明确拒绝。
- 仅开放 simulate，没有真实模型请求、质量审核结论或真实题库查询。取消、SSE、完整任务恢复、累计真实预算和 live 预检依赖 P5。
- 正式导入接受 v1 应用交换文件；旧演示迁移依赖 P6。尚未保存的修改只保留当前页面，刷新前需修复保存或导出，不额外建立浏览器数据库。
- 修改 Schema／角色／字段引用后若违反契约，服务端明确拒绝；不会自动补授权、更换角色或改写映射。目录中被 ToolNode 使用的绑定不能直接禁用，需先移除或更改节点；拒绝原因会显示。
- 实际环境为 macOS arm64、Python 3.13.1、Node.js 24.14.0、Chrome 159、PostgreSQL 17.12。Docker、Python 3.10 实际运行、公网部署和跨浏览器完整验收未执行。
- 原 SQLite 业务数据保持原样，未清理历史记录。下一任务是 P4，须另获阶段授权。

## 2026-12-14 · P4 审核与有限修订

**状态：P4.1 / P4.2 / P4.3 已完成。** 本轮按 P4 指令完成完整学习模板，不进入 P5。模型均为明确的服务端受控夹具，没有真实供应商请求，结果属于工程路径验证。

### 模块、契约和执行

| 单元 | 实际交付 |
| --- | --- |
| P4.1 | `workflow/regions.py` 和编译器支持声明的闭合修订区域、唯一 feedback、独立角色、禁止侧入口／重叠／绕过批准、初稿与修订同类型、当前候选与反馈槽位；运行时按配置推进，不使用学习／角色名称分支 |
| 候选与执行 | 每次节点执行独立 execution_id；CandidateRecord 保留候选 ID、修订序号、前版关联、内容／哈希及当前实际工具来源；旧候选／节点记录不覆盖 |
| P4.2 | `workflow/review.py` 实现 `sum_lte-1`，独立核对分段合计、报告 total 与冻结上限；required 失败或未知不能批准，已阻断时不调用审核模型 |
| 独立审核适配 | 复用未修改的 `conversation.delivery.ReviewVerdict` 与 parse_review，保留三项判断、精确原文和实际尝试；外层 WorkflowReviewResponse 增加具体工具引用，将 allow/revise/refuse 映射为 pass/revise/reject |
| 工具证据 | call_id 必须成功、计次并属于当前候选实际执行或明确消费的数据；摘录同时匹配实际结果和候选使用字段；旧候选私有调用、失败／虚构记录不能冒充当前工具事实 |
| P4.3 | route 与修订入口分别核对次数，修订不重置原模型／工具预算；批准绑定 run、实际版本／预览、语义和规则哈希、候选与审核执行及 attempt；结束时重算检查、重构审核输入并核对最终对象 |
| PostgreSQL | 新增 `002_review.sql`，四类证据表、归属外键、不可变触发器和 runs.approval_id；保存批准及最终成功事务分别读取实际持久化记录复核；原 001 校验和不变 |
| 前端与 API | 新增 candidates / checks / reviews / approvals 查询，详情展示所有候选、检查数值、未调用／实际独立审核、三项判断、工具引用和批准；运行设置支持 0–3 次修订，使用表单支持四条学习夹具 |
| 例子与指南 | `examples/workflow_review_demo.py`，以及 [审核与精确交付指南](WORKFLOW_REVIEW.md)；README 更新完整学习画布及审核证据截图 |

普通图继续使用 workflow-1.0 计划与哈希；包含修订区域的计划使用 workflow-1.1。只读核对 P3 数据库中 3 个真实已保存版本，新代码仍能重建相同计划及哈希，未改写旧版本。原 P0 配置格式与六份公共 Schema 不变；旧对话审核枚举、解析、文本检查器和原 SQLite 未修改。新增工作流证据类型和审计函数从 workflow 公共命名空间导出。

`sum_lte` 读取整数分钟并核对实际求和与报告合计，缺失／空集合／不明确值为 unknown。required 失败走 revise，未知走 reject；必要检查通过后才调用独立审核。审核无效原响应保留在 model-attempts，不生成有效批准。格式恢复（显式最多 1 次）也沿用原任务模型额度；工具伪造／权限错误不会作为普通格式问题自动恢复。

候选产生后清除当前批准。成功出口只交付整个 approved_candidate，规则、候选、冻结输入、审核实际身份或输出改变均不能复用批准。最终对象用规范化 JSON 哈希比较，区分整数／浮点／布尔表示；数据库提交还复核真实保存的候选、检查、审核和调用来源，不以运行时内存中的批准冒充已持久化批准。

### 复现与验证

```sh
python -m pip install -e '.[studio]'
# 升级前停止旧 worker，设置服务端 AGENT_HARNESS_DATABASE_URL 后：
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
# 打开工作台，新建完整学习审核模板，选择相应 learning_*_v1 夹具。

# 无数据库的实际内核例子：
python examples/workflow_review_demo.py --scenario revise
python examples/workflow_review_demo.py --scenario revise --without-tools
```

| 路径 | 实际结果与独立计数（模型／工具／Agent） |
| --- | --- |
| 直接通过 | 15 → 检查通过 → 实际独立审核 → 已批准对象交付；4 / 2 / 3 |
| 修订通过 | 18 → 检查阻断且审核 attempt_id=null → 修订为 15 → 新检查和真实审核 → 交付；6 / 4 / 5 |
| 修订耗尽 | 18 → 17，仍超限，revision_exhausted；5 / 4 / 5，最终 output=null |
| 审核拒绝 | 检查通过后实际 refuse，review_rejected；4 / 2 / 3，最终 output=null |
| 不启用内部工具 | 18→15；4 / 0 / 5，第一次阻断仍没有审核模型尝试 |
| 零次／三次修订 | 零次不进入修订节点；三次保留 0、1、2、3 四版候选及独立审核执行，达到配置上限后拒绝 |

| 检查 | 实际结果 |
| --- | --- |
| 开发起点 | 工作区干净，基线发现 653 项；本轮初始未设测试库变量，636 项执行通过、17 项数据库检查明确跳过，未把跳过当作通过 |
| 工作流专项 | 69 项通过（随后增加三次修订边界后为 70 项）；新审核文件 15 项及多组破坏案例通过 |
| 实际 PostgreSQL 17.12 + HTTP | 25 项通过，含四条 P4 路径、批准写入失败、最终事务错误批准拒绝、不可变性和重启后证据读取 |
| 完整 Python／独立发行安装 | 671 项通过、无跳过；安装包包含新迁移、模块、模板、正式页面及例子，资源完整性通过 |
| 正式前端 Node.js | 6 项通过 |
| 实际 Chrome | 20 项交互检查通过；1600×1050 与 390×844，候选和失败记录刷新可读，无横向页面溢出 |
| 原独立演示 | 40 项核心检查通过，原演示历史文件哈希未变 |
| 兼容与格式 | 六份根／包内 Schema 一致，Python 3.10 语法、依赖检查、静态资源同步、文档链接和差异格式通过；未使用 Python 3.10 解释器运行 |

新检查包含未知 required 检查、错误候选 ID／摘录／审核角色／purpose／原始响应、修改冻结输入／规则／最终对象、浮点表示替换整数、伪造／过期工具 call_id、失败工具冒充成功、修订中的共享工具／模型额度耗尽、审核格式恢复计次和批准写入失败。四条主要路径同时在真实 PostgreSQL 服务与正式页面复现。失败记录保留；未批准候选只显示在历史执行证据中，不出现在最终回复。

收口还修复了实际发现的问题：连续提交时，旧结果会在新任务等待受理的短暂阶段仍然显示，现明确显示提交中并清空旧结果；批准存储失败时原 Agent 计数为 0，但已有 3 条实际执行记录，现与节点首次保存同事务计数，终态复核三个计数，新故障检查确认 3／4／2；学习画布左向与同列连线改为绕行，避免穿过节点造成方向误读。没有回写历史故障任务的旧计数或清理历史记录。

原始证据位于 `.verification/studio/P4/`，含初次失败和复测日志、真实浏览器报告／截图、P3 计划兼容证明、内核例子、完整检查与独立安装报告；展示截图另放 `studio-web/`。测试中修正了连续提交等待条件，不以旧页面终态代替新任务完成。

### 限制与接续

- 首版修订区域采用明确的闭合拓扑，成功／拒绝直接结束；不支持重叠、嵌套、自由环或批准后追加未经审核的模型润色，会编译拒绝。
- 程序检查目前为声明的结构化 sum_lte；旧文本检查仍原样可用，没有自动把它们当作本候选的检查。真实内容正确性、真实模型表现和题库真实性未验收，不能由受控夹具推断。
- 服务继续只开放 simulate。累计预算、live 预检、取消／完成竞争、完整恢复与 SSE 是 P5；旧演示迁移是 P6，未提前实施。
- 原数据库升级须先停止旧 worker 并明确执行新增迁移；没有自动建表、自动修复校验和或改写旧快照。
- Python 3.10 实际运行、Docker／公网部署、跨浏览器完整验收与备份恢复未执行。下一阶段为 P5，须另获授权。

## 2026-12-14 · P5 任务可靠性

**状态：P5.1 / P5.2 / P5.3 已完成。** 本轮只实施 P5，未进入 P6。所有模型验证使用受控夹具或本地 MockTransport；真实供应商请求为 0，原在线停止要求保持有效。

### 任务单元与实际交付

| 单元 | 代码与行为 |
| --- | --- |
| P5.1 | `studio/jobs.py` 使用数据库 admission_state 行锁核对幂等、请求哈希与活跃容量；取消先提交标记再等待终态，完成／取消锁定同一任务；整体 deadline_at 持久化，重试创建新 run_id 并保留 retry_of、原快照、模式和输入 |
| P5.2 | `003_reliability.sql` 增加模式隔离的累计账户、不可变调整历史、任务期限／重试来源和 HTTP 记录；`result_store.py` 按任务行→账户行顺序，在同一短事务内核对两级额度、写计次记录和事件；原迁移校验和不变 |
| 累计额度 | `budgets.py` 显式修改总上限，核对 edit_version 和已消耗，记录非秘密依据；已受理失败／取消／超时／未知均不退还，额度拒绝不执行且不计次；重启不重置账户、不补发模型／工具 |
| 内核边界 | 模型与工具支持宿主提交的未计次拒绝，保持内存和持久化计数一致；新增 outcome_unknown 与 interrupted 记录状态，宿主传入剩余期限；共享代码调整限于现有 workflow 命名空间 |
| P5.3 | `events.py` 重放持久化、每任务顺序事件，支持 SSE / Last-Event-ID / 终态通知；原 JSON 查询保留；正式前端订阅事件并只读查询恢复，断线不会取消或重新提交 |
| 实际预检 | `profiles.py` 按现有 DeepSeek／Gemini 公共设置生成真实模型、固定参数及输出能力，核对冻结描述、客户端、固定工具与模式；缺失／改变／旧动作客户端明确拒绝，不切换模拟 |
| 受控真实传输 | `transport.py` 只允许授权且已提交预留的活动 live 尝试；禁用底层 HTTP 重试／重定向，一次尝试最多一条传输记录；请求身份、完成码和未知结果分别保留，不存密钥 |
| 正式页面 | 取消确认、原快照重试、只读刷新／重连、运行条件检查、模拟／真实模式、累计额度与调整历史；逻辑尝试／已记录 HTTP／工具／未知用量分别展示；真实模式停止时禁止提交 |

新增 API：`GET /budget-accounts`、`PUT /budget-accounts/{id}/limit`、`GET /budget-accounts/{id}/changes`、`POST /applications/{id}/preflight`、`POST /runs/{id}/cancel`、`POST /runs/{id}/retry`、`GET /runs/{id}/http-requests`，前缀均为 `/api/v1`。版本保存增加 mode，校验支持 mode 参数，运行必须匹配版本冻结模式。`GET /runs/{id}/events` 按 Accept 返回 SSE 或原 JSON。

累计账户只在明确迁移时创建并统计已有计次记录；新库 simulate 上限为 10000，live 为 0，旧库 live 不增加可用次数。重启不建新账本、不清零消耗。原对话／在线验收文件账本未改动、未加额度；测试调整仅作用于独立测试库账户，保留实际消耗和授权依据。

真实模式的代码要求服务端在线开关、非秘密授权依据、配置齐全的档案、受支持工具及持久化余额同时满足。本轮未设置实际在线授权，未使用真实供应商网络。保存 live 版本和预检不执行模型；持有密钥或提高上限不构成恢复在线许可。

### 使用步骤

先停止旧 worker，对同一平台库明确执行 `python -m agent_harness.studio migrate`，再运行 `python -m agent_harness.studio serve --port 8321`。新增迁移为 003；001／002 及 P0 配置格式、六份根／包内公共 Schema 保持原样。

新建「自定义角色文案」应用，填写 message，使用 slow_schema_v1 验证取消；取消确认后用原快照重试，编辑当前草稿不改变这次重试来源。URL 保留任务 ID，刷新仅查询。顶部累计额度可以查看已受理次数，显式调整总上限需填写依据；调整不清零，也不自动开放真实模式。完整接口、状态和在线边界见 [任务可靠性指南](JOBS_AND_RELIABILITY.md)。

### 实际检查

| 检查 | 结果 |
| --- | --- |
| 开发起点 | 工作区干净，HEAD 为 P4 的 6b425857；独立 PostgreSQL 测试库下，原 671 项全部通过、无跳过 |
| 新 P5 专项 | 18 项，使用实际本地 HTTP／SSE、PostgreSQL 17.12；累计模型／工具竞争与幂等、取消／完成分别使用独立连接和真实行锁，不以进程锁代替数据库并发 |
| 完整 Python | 689 项通过、无跳过；包含旧服务 25 项及新 P5 的 18 项，以及原工作流／对话／工具／CLI 等回归 |
| 独立发行安装 | 仓库外全新环境非 editable 安装，689 项通过、无跳过；模块／资源与发行物逐字节一致，旧 CLI 与会话恢复检查通过 |
| 正式前端 Node.js | 10 项通过，含 SSE 重复／间隙／断开、读取串行与导航丢弃、显式取消和重试幂等键 |
| 实际 Chrome | 25 项通过，包含原完整审核路径、桌面／窄屏、取消确认、重试与刷新、实际断网重连、显式额度调整和 live 停止状态；无页面脚本异常 |
| 原独立演示 | 40 项通过；原演示及旧模块、SQLite、001／002 等 80 个受保护文件哈希一致 |
| 数据核对 | 两个 P5 测试库累计数与所有实际 charged 记录逐项相等，事件序号连续且等于任务计数；只读重建 P3 的 11 个及 P4 的 8 个已保存版本，计划与哈希一致 |
| 契约和资源 | 六份 Schema、8 个正式页面资源同步、依赖检查、Python 3.10 语法解析、文档链接与差异格式通过；没有使用 3.10 解释器运行 |

新专项实际覆盖：同键同请求／冲突／响应丢失重发、独立连接等待同一数据库受理锁、累计模型与工具余额竞争、取消与成功竞争、超时未知结果、工具超时／取消／失去调度归属、不自动重放与不退款、协议格式恢复独立计次、HTTP 503／读取错误／错误 JSON、预留事务失败阻止请求、未知用量、模式／档案／客户端不兼容、原学习快照重试的批准来源、重启保留累计账目及 SSE 游标重放。原服务检查继续覆盖容量不足、权限失败、保存失败、第二实例和迁移校验等。

本轮实际发现并修复：初次新增迁移字段撞 PostgreSQL 保留字、预览插入占位数错误、供应商异常诊断可为空、重试从数据库读出的快照 UUID 需转为公共记录的字符串；整体期限与内层取消竞争曾留下 started HTTP，现终态事务同时将待确认记录结清为 unknown；实时节点事件让原浏览器检查过早命中“已完成”，现明确检查任务状态；网络中断时页面标注最后确认状态，重连后只读核对；宿主跟踪已发送取消信号，避免重复中断保存，兼容 Python 3.10 而不依赖 3.11 的 Task.cancelling；受理／额度／HTTP 的数据库锁等待结束后重新核对归属，新增实际断开锁会话的检查确认不会等待后继续受理。

独立安装的首轮检查发现新增空白模板测试依赖源码目录，已改为通过正式模板 API 读取；复测在仓库外非 editable 安装环境完成全部回归、资源逐字节校验及旧 CLI／会话恢复路径。

初次失败与复测记录均保存在 `.verification/studio/P5/`；包含基线、专项与完整日志、真实 Chrome 报告／截图、保护文件和数据库核对、发行安装报告。GitHub 展示新增取消确认截图，其余历史截图及旧演示验证未改写或清理。

### 限制和下一阶段

- 未运行真实供应商，也没有验收实际内容质量、延迟、计费或供应商侧取消。用量未知保持 null；本地 MockTransport 的 HTTP 记录不能宣称真实线上请求成功。
- HTTP started 在交给传输层前提交，进程崩溃可能无法确定是否送达，按 unknown 保留计次。取消协程不保证外部供应商或同步线程已停止。P5 前的任务无 HTTP 记录，不倒推历史次数或费用。
- 服务重启只标记 interrupted，不恢复调用栈或工具执行；需用户明确重试。网络错误不自动重发业务请求，刷新不恢复未提交表单或页面内尚未确认提交的标识。
- 当前仍是本地、单用户、单 worker；没有公网／多用户权限、跨浏览器完整验收、Docker 实测、数据库备份恢复或 Python 3.10 解释器实测。
- 下一步为 P6 迁移与打包收尾，须另行授权；未改写旧演示配置或提前实施迁移入口。
