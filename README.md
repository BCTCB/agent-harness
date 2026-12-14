<div align="center">

# Agent Harness

**用配置编排多 Agent，让工具调用、执行预算与交付过程可验证、可追溯。**

Configuration-driven agents · Structured workflows · Authorized tools

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Version](https://img.shields.io/badge/version-0.1.0-blue)
![Status](https://img.shields.io/badge/Studio-P0%E2%80%93P5%20implemented-0F766E)

[快速开始](#快速开始) · [界面预览](#界面预览) · [开发进度](#开发进度) · [文档导航](#文档导航)

</div>

Agent Harness 是一个独立 Python 包，提供配置驱动的多 Agent 对话、结构化工作流、工具授权、预算控制和独立审核能力。你可以把它嵌入自己的应用，也可以通过 CLI 使用已有的对话接口。

仓库同时包含 **Agent Harness Studio** 的可视化编排演示和正在建设的正式工作流内核。当前已完成配置契约、普通无环图与有限审核修订的 Python 执行内核、PostgreSQL 本地服务及正式网页接入。可在工作台编辑正式配置、保存版本、提交模拟任务，并使用取消确认、原快照重试、累计额度和事件重连。真实接入默认停止。

## 主要能力

| 能力 | 当前实现 |
| --- | --- |
| 配置驱动 | 角色、提示词、模型档案、输入映射、节点与连线均由配置声明 |
| 工作流编译 | 入口与出口、普通图无环、前序数据依赖、Schema 类型检查、不可变快照、语义哈希和闭合修订区域 |
| 结构化执行 | 开始、生成 Agent、工具、条件、结束节点；严格 JSON 与输出 Schema 校验 |
| 两类工具调用 | Agent 内部工具循环与独立工具节点，共享任务工具预算 |
| 权限与预算 | 应用绑定、角色授权、节点开关、任务／累计调用额度、上下文字符与执行期限 |
| 执行证据 | 按 run_id / execution_id 保存输入输出、模型尝试、工具身份、错误和已知用量 |
| 多 Agent 对话 | 版本化 Agent / Team 定义、串行委托、多轮上下文、SQLite 会话保存与 CLI |
| 审核与诊断 | 工作流与原对话接口均有独立审核；精确批准、模型错误分类与可选 Langfuse 观测 |

工作流内核通过公共 `LLMClient.generate` 接口接收注入的模型客户端。已有供应商接入包括 DeepSeek 与 Gemini；离线例子使用明确的受控模型夹具，不需要密钥。

## 界面预览

以下为 **正式工作台**，页面直接读写 PostgreSQL 服务：画布配置、角色授权、版本和执行证据均已接入 API。

![Studio 完整学习审核编排](studio-web/preview-learning.png)

![候选检查与独立审核](studio-web/preview-review.png)

![取消后保留实际计次与未知结果](studio-web/preview-cancel.png)

<details>
<summary>查看服务端结果与窄屏布局</summary>

![服务端执行结果及计数](studio-web/preview-result.png)

<img src="studio-web/preview-narrow.png" alt="正式工作台窄屏布局" width="390">

</details>

旧版 [studio-demo 独立演示](studio-demo/README.md) 保留原样，仍可脱离后端运行。它的本地演示结果与正式服务记录相互独立。

## 快速开始

需要 **Python 3.10+**。以下命令从仓库源码安装，包含工作流所需的可选依赖。

```bash
git clone https://github.com/BCTCB/agent-harness.git
cd agent-harness

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[workflow]'
```

Windows PowerShell 使用 `.venv\Scripts\Activate.ps1` 激活环境。

### 1. 跑通工作流内核

```bash
python examples/workflow_demo.py
```

示例执行真实的图路由和工具边界：

```text
开始 → 工具节点读取模拟题库 → Agent 请求求和工具 → 返回结构化结果
```

预期结果：`completed`，2 次受控模型尝试、1 个 Agent 步骤、2 次工具调用，实际计算 `5 + 8 + 2 = 15`。题库是固定模拟数据，求和工具执行实际纯函数；没有真实模型请求，也没有独立内容审核。

工具节点与 Agent 内部调用分别记录 `node` / `agent` 来源，并共享同一任务的工具额度。配置、连线或输入映射改变后，实际执行路径与数据随之改变。

完整审核例子可直接运行：

```bash
python examples/workflow_review_demo.py --scenario revise
```

它通过实际检查与独立审核走完「18 分钟 → 修订为 15 分钟 → 批准交付」，保留两版候选及真实工具证据；也可选择 pass / exhaust / reject。详见 [审核与有限修订](docs/studio/WORKFLOW_REVIEW.md)。

### 2. 打开可视化演示

在项目根目录运行：

```bash
python -m http.server 4173 --bind 127.0.0.1 --directory studio-demo
```

然后打开 [http://127.0.0.1:4173](http://127.0.0.1:4173)。也可以直接用浏览器打开 `studio-demo/index.html`。

推荐体验：创建学习模板或工具节点示例 → 编辑角色与映射 → 校验 → 试运行 → 查看工具证据 → 保存版本。数据保存在当前浏览器，完整操作见 [演示说明](studio-demo/README.md)。

### 3. 使用已有对话 CLI

```bash
agent-harness --help
agent-harness validate --definition examples/definitions/learning/team.json
agent-harness inspect --definition examples/definitions/learning/team.json --json
agent-harness demo --definition examples/definitions/learning/team.json
```

这些检查与 `demo` 不发起模型请求。真实对话需要显式配置供应商环境，详见 [CLI 指南](docs/CLI.md)。

### 4. 启动正式工作台与 API

先按 [服务与数据库指南](docs/studio/SERVICE_AND_STORAGE.md) 启动 PostgreSQL 17，并在服务端设置 `AGENT_HARNESS_DATABASE_URL`，然后运行：

```bash
python -m pip install -e '.[studio]'
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
```

打开 [正式工作台](http://127.0.0.1:8321/)，选择「工具节点示例」模板即可编辑和运行；页面说明见 [正式前端指南](studio-web/README.md)。也可打开 [API 文档](http://127.0.0.1:8321/docs)，或运行 `python examples/studio_api_demo.py`，通过实际 HTTP 创建应用、冻结版本、执行模拟任务并查询工具证据。P5 已支持取消、重试、累计额度与 SSE；真实模式需另行明确授权与预算，当前保持停止。操作和接口见 [任务可靠性指南](docs/studio/JOBS_AND_RELIABILITY.md)。

## 工作流配置

正式格式使用结构化引用，布局与执行语义分开保存。例如，一个生成节点可以声明：

```json
{
  "id": "compose",
  "type": "agent",
  "name": "撰写文案",
  "role_id": "editor",
  "operation": "generate",
  "task": "根据明确提供的请求撰写文案。",
  "inputs": {
    "request": {"source": "input", "path": ["message"]}
  },
  "output_schema_id": "document",
  "tool_mode": "off"
}
```

节点自身不决定后继，运行顺序由连线决定。工具参数可以引用已执行节点的数据，或使用显式固定 JSON 值。角色名和节点 ID 不绑定特定业务主题。

| 示例 | 用途 |
| --- | --- |
| [自定义文案助手](docs/studio/examples/custom-role.workflow.json) | 自定义角色、文本输出与实际 text_stats 工具；P1 可运行 |
| [工具节点学习助手](docs/studio/examples/tool-node.workflow.json) | 显式题库节点与 Agent 内部求和；P1 可运行 |
| [完整学习审核流程](docs/studio/examples/learning.workflow.json) | 已支持程序检查、独立审核、候选槽位和有限修订；P4 可执行 |

前后端共用的配置 Schema 从 Pydantic 类型生成：

```bash
python -m agent_harness.workflow.export_schemas --check
python -m agent_harness.workflow.export_schemas --check-packaged
```

四份正式 Schema 位于 [schemas/](schemas/)；完整字段、错误定位和受支持的输出 Schema 子集见 [配置契约](docs/studio/WORKFLOW_CONTRACTS.md)。编译与执行 API 见 [工作流内核指南](docs/studio/WORKFLOW_RUNTIME.md)。

## 开发进度

| 模块／阶段 | 状态 |
| --- | --- |
| Python 对话、委托、工具、审核与 CLI | 已实现，保留原公开接口 |
| 独立 Studio 前端演示 | 已实现，本地模拟运行 |
| P0：配置契约与基线 | 已完成 |
| P1：工作流编译与执行内核 | 已完成，支持无反馈环工作流与两类工具调用 |
| P2：服务与 PostgreSQL 存储 | 已完成，应用／版本／任务／工具证据通过真实 HTTP 与 PostgreSQL 验证 |
| P3：正式前端接入 | 已完成，正式画布、自动保存、版本、服务端模拟与工具证据 |
| P4：工作流审核与有限修订 | 已完成，程序检查、独立审核、受限修订与精确候选交付 |
| P5：任务可靠性 | 已完成，幂等、取消确认、原快照重试、持久化累计额度、SSE 和实际档案预检 |
| P6–P7：迁移打包与完整验收 | 待实现 |

**当前边界：** 新工作流已支持程序检查、独立审核与有限修订，保留原对话审核协议。正式服务默认受控模拟，真实模式代码具备授权与预算门槛，本轮没有真实供应商请求。服务重启只确认遗留任务中断，不补发调用。正式 Studio 使用 PostgreSQL，旧对话接口继续使用自身的 SQLite 存储。

设置独立测试数据库变量并安装 studio 依赖后，截至 **2026-12-14**，当前环境的 Python 测试 **689 项通过**（包含独立 PostgreSQL 17.12 上的服务检查），正式前端状态／API 测试 **10 项通过**、真实 Chrome **25 项交互检查通过**，独立演示核心测试 **40 项通过**。这些是工程验证结果，不代表真实模型的内容质量验收通过。Python 运行验证环境为 3.13.1，3.10 目标目前仅补充语法检查。

阶段事实、检查命令和未验证范围见 [Studio 实施记录](docs/studio/IMPLEMENTATION_STATUS.md)；旧模块的历史验收见 [测试报告](TEST_REPORT.md)。

## 开发与验证

```bash
# Python 检查；服务集成检查另需 studio 依赖与独立 PostgreSQL 测试库变量
LANGFUSE_TRACING_ENABLED=false python -m unittest discover -s tests

# 工作流契约与执行检查
LANGFUSE_TRACING_ENABLED=false python -m unittest discover -s tests -p 'test_workflow*.py'

# 正式前端状态与 API 检查（Node.js），以及原独立演示回归
npm --prefix studio-web test
npm --prefix studio-demo test
python scripts/build_studio_web.py --check

# 原定义 Schema 一致性
python -m agent_harness.conversation.definitions.export_schemas --check
```

DOM 与实际浏览器检查的额外依赖见 [前端验证说明](studio-demo/README.md#检查命令)。构建与安装包验证见 [打包指南](docs/PACKAGING.md)。

## 项目结构

```text
src/agent_harness/
  studio/            本地 API、PostgreSQL、迁移、应用版本与任务服务
  workflow/          工作流契约、编译、引用、执行器与工具边界
  conversation/      定义、Agent、委托执行、存储、交付与评测
  providers/         公共模型接口、DeepSeek 与 Gemini
  tools/             公开工具类型与授权注册表
  review/            原生成／审核接口
  react/             原 ReAct 循环
  observability/     用量、错误诊断、进度与追踪
  cli/               命令行入口
studio-web/          正式工作台源码、截图、API／状态层与真实浏览器检查
studio-demo/         独立浏览器演示、截图与前端测试
schemas/             生成的公共 JSON Schema
examples/            离线例子、定义包与工作流演示
deploy/              PostgreSQL 17 Compose 与环境字段示例
tests/               Python 离线与可选真实 PostgreSQL／HTTP 检查
docs/                API、实现方案、阶段记录与使用指南
```

## 文档导航

| 你想做什么 | 从这里开始 |
| --- | --- |
| 使用正式可视化编排 | [Studio 工作台](studio-web/README.md) |
| 脱离服务体验原演示 | [Studio 演示](studio-demo/README.md) |
| 运行完整审核／修订闭环 | [审核与精确交付](docs/studio/WORKFLOW_REVIEW.md) |
| 定义和运行工作流 | [配置契约](docs/studio/WORKFLOW_CONTRACTS.md) · [执行内核](docs/studio/WORKFLOW_RUNTIME.md) |
| 查看正式平台路线与进度 | [实现方案](docs/studio/IMPLEMENTATION_PLAN.md) · [事实记录](docs/studio/IMPLEMENTATION_STATUS.md) |
| 使用 Python 库接口 | [Python API 详解](docs/PYTHON_API_GUIDE.md) |
| 配置多 Agent 团队 | [定义规范](docs/DEFINITION_SPECS.md) · [定义加载](docs/DEFINITION_LOADING.md) |
| 使用对话与委托 | [运行时](docs/CONVERSATION_RUNTIME.md) · [委托机制](docs/DELEGATION.md) |
| 保存和恢复会话 | [会话存储](docs/SESSION_PERSISTENCE.md) |
| 取消、重试、累计额度与事件重连 | [任务可靠性指南](docs/studio/JOBS_AND_RELIABILITY.md) |
| 启动正式 API 与数据库 | [服务与 PostgreSQL](docs/studio/SERVICE_AND_STORAGE.md) |
| 使用命令行 | [CLI 指南](docs/CLI.md) |
| 检查审核与运行诊断 | [交付与验收](docs/DEMO_ACCEPTANCE.md) · [事件与观测](docs/EVENTS_AND_OBSERVABILITY.md) |

欢迎通过 [Issues](https://github.com/BCTCB/agent-harness/issues) 反馈问题或提交改进建议。报告问题时，请附上运行模式、配置示例、复现步骤与脱敏错误记录。
