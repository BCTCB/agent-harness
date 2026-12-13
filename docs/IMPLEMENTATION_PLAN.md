本方案面向 Agent Harness 的下一阶段建设，修订日期为 2026-11-18。当前明确的目标是：用户提前在指定目录写入结构化 Agent 定义，定义包含 Prompt、协作规则、上下文和其他运行设置；项目初始化时读取并验证定义，由 Agent Factory 创建实例，再通过通用运行时进行多 Agent 对话。CLI 为首个交互入口，健康管理作为可替换的示例配置。本文取代之前以纯 Prompt 文件或具体健康业务模块为中心的设计。第 01–10 步现已实现；本次收口日期为 2026-11-19。下文示意以实际接口文档和阶段状态记录为准，在线语义质量尚未评估。

**1. 交付目标：** 用相同运行代码，通过更换声明式定义包，运行不同主题、角色组合和协作策略的对话。

用户编写的文件称为 AgentSpec 和 TeamSpec；Schema 是约束这些定义文件的结构规范。AgentSpec 包含 Prompt，但还包含程序需要执行的配置。用户调整角色、主题和协作关系，通过编辑定义文件完成，无需编写领域 Python 代码。

首个完整交付包含定义目录读取、Schema 与跨文件校验、Agent Factory、实例注册、CLI 多轮对话、消息协作、会话保存恢复、调用记录、预算与异常处理，以及离线测试和真实模型评测入口。

动态创建发生在初始化阶段。用户提前编写定义，模型在运行中选择已有角色协作；不临时生成新角色定义。首版不要求监听运行中文件变化。对话中产生的建议和计划保留为会话文本，不建设健康档案数据库、饮食运动 CRUD 或业务操作提交系统。现有通用工具接口保留兼容，对话模式默认不注册业务工具。

**2. 定义、Prompt 与框架的边界：** 结构化配置声明机制，Prompt 定义语义行为，运行程序解释并执行已实现的机制。

| 内容 | 定义位置 | 执行方式 |
| --- | --- | --- |
| 角色身份、语气、服务范围和对话方法 | AgentSpec.prompt | 模型按系统 Prompt 生成对话 |
| 何时向协作者咨询、如何组织问题和吸收建议 | Prompt | 模型在已允许的范围内选择动作 |
| 允许联系的角色、上下文策略和模型档案 | AgentSpec 结构化字段 | 框架校验并执行 |
| 团队入口、协作模式、全局调用预算及期限 | TeamSpec | 调度器确定性执行 |
| 文件加载、实例生命周期、历史、消息路由和异常 | 框架通用代码 | 不包含领域判断 |

例如 Prompt 建议向 reviewer 咨询，实际执行还需通过 allowed_recipients 检查。结构化规则与 Prompt 发生冲突时，程序规则决定动作是否可执行，不能仅靠把限制写入自然语言来实现执行约束。

Schema 只能描述框架已经实现的能力。首版实现 delegation 协作模式，未知模式或字段在初始化时拒绝；以后新增并行咨询等通用机制时，扩展运行实现和版本化 Schema。场景变化依靠定义内容完成。

**3. 启动定义包：** 使用 JSON 定义文件，长 Prompt 可内联或引用独立 Markdown 文件。保持 Python 3.10+ 兼容，初期不增加 YAML 依赖。

```text
definitions/
  health/
    team.json
    agents/
      host.agent.json
      advisor.agent.json
      reviewer.agent.json
    prompts/
      host.md
      advisor.md
      reviewer.md
  learning/
    team.json
    agents/
      tutor.agent.json
      checker.agent.json
    prompts/
      tutor.md
      checker.md
schemas/
  agent.schema.json
  team.schema.json
```

team.json 是启动入口，声明 Agent 定义目录。加载器扫描指定目录顶层的 *.agent.json 并稳定排序；旁边的 Markdown、说明文件及其他 JSON 不会自动创建 Agent。agent_id 由文件中的 id 明确声明，不由文件名推断。实例额外拥有独立 instance_id；文件重命名不改变角色身份。

一个 Agent 定义对应一个实例。业务或主题信息只存在于定义包中，通用核心不识别 health、tutor 等具体角色名。

AgentSpec 示意：

```json
{
  "schema_version": "1",
  "id": "host",
  "description": "与用户交流并协调其他角色",
  "prompt": {
    "text": "你负责与用户交流，按需要咨询顾问或审阅者，并综合意见回应用户。"
  },
  "model_profile": "default",
  "context": {
    "history": "user_visible",
    "max_chars": 24000
  },
  "collaboration": {
    "allowed_recipients": ["advisor", "reviewer"]
  }
}
```

长 Prompt 可将 prompt 改为 {"file": "../prompts/host.md"}。text 和 file 必须且只能出现一个，解析后的内容必须非空；引用相对 Agent 定义文件解析，解析结果与文件内容纳入快照。

TeamSpec 示意：

```json
{
  "schema_version": "1",
  "id": "health_dialogue",
  "agents_dir": "agents",
  "entry_agent": "host",
  "collaboration": {
    "mode": "delegation",
    "max_depth": 3
  },
  "runtime": {
    "max_model_calls_per_turn": 8,
    "timeout_seconds": 120
  }
}
```

TeamSpec 只声明通用机制，不重复写每个角色的 Prompt。AgentSpec 的可联系对象组成允许的协作图；TeamSpec 选择运行模式和团队范围约束。审阅、汇总等语义职责来自角色 Prompt；指定某角色叫 reviewer 不自动形成强制审核门控。

模型档案由宿主提供，所有角色默认可以使用相同模型，不要求为每个 Agent 部署新模型。AgentSpec 只引用已经配置的档案名，API Key 从环境变量读取，不写进定义包或快照。

context.history 首版支持 none 和 user_visible。none 只提供当前调用需要的任务与明确传入的消息，user_visible 允许在预算内加入用户可见历史；协作者的全部记录不因此自动共享。max_chars 是框架的输入预检预算，不等同于所有模型的精确 token 上限。

**4. 加载和校验：** 初始化分成读取、结构校验、引用校验、编译、实例化五步。

```text
DefinitionLoader
  -> SchemaValidator
  -> TeamValidator
  -> SpecCompiler
  -> AgentFactory
  -> AgentRegistry
  -> ConversationRuntime / CLI
```

DefinitionLoader 读取 TeamSpec、扫描 Agent 定义和解析 Prompt 文件。使用严格 Pydantic 模型作为定义源，导出 JSON Schema 供文档、编辑器和外部工具使用；程序按相同类型模型验证，避免维护两套字段规范。版本化定义在不支持时明确拒绝，不静默忽略未知字段。

SchemaValidator 检查版本、必填字段、字段类型、非空 Prompt、合法 ID、支持的模式与上下文策略、正数预算和 text/file 互斥规则。

TeamValidator 检查 Agent ID 唯一、入口存在、可联系角色引用有效、模型档案存在、Agent 设置与团队预算兼容。不存在的角色名或仅在 Prompt 文本中出现的角色描述，不能作为有效接收方。协作图可以包含循环，由全局预算、深度和运行栈限制处理；不能假设任意多 Agent 图都是无环图。

SpecCompiler 生成不可变的 ResolvedAgentSpec 和 ResolvedTeamSpec，包含解析后的完整 Prompt、来源、定义版本、内容哈希、模型档案和实际执行策略。文件与 Prompt 路径解析结果一并记录。

所有定义验证通过后才调用 Factory。初始化错误汇总定位到文件和字段，在模型请求前结束。实例化失败时清理已创建资源，不留下部分可用会话。初始化本身不发出付费模型请求。

**5. Agent Factory：** 负责把验证后的定义装配成统一 Agent 实例。

`await AgentFactory.create(resolved_spec, runtime_services)` 返回包含角色 ID、实例 ID、Prompt、模型客户端引用、上下文策略及协作权限的 AgentRunner。不同角色不对应不同 Python 子类。

Factory 不通过模型生成角色，不解释健康业务，不负责决定对话中何时咨询谁。共享模型客户端与连接池不共享角色上下文。AgentRegistry 按当前会话的 agent_id 提供查找，并管理实例释放。

实例 Prompt、协作图和上下文设置在该会话内冻结。编辑文件后创建新会话读取新版本；恢复旧会话时根据保存的完整定义与 Prompt 快照，经由同一 Factory 创建新运行实例，保持 agent_id 稳定。后续如增加显式重载，需要记录生效边界。

**6. 多 Agent 消息协议：** 首版 delegation 模式提供 delegate 和 reply 两类动作。

```json
{"action": "delegate", "recipient": "advisor", "content": "请根据当前对话给出建议。"}
```

```json
{"action": "reply", "content": "这里是面向接收方的回答。"}
```

delegate 请求协作者，reply 完成当前调用。协作者的回复返回调用者，入口 Agent 的回复返回用户并结束本轮。后续用户发言启动新轮次，保留会话。

调度器每次检查接收方在 Registry 中存在、属于调用者 allowed_recipients、深度和总预算仍允许。模型输出不能修改协作图、冒充其他发送者或绕过上下文策略。框架把当前角色、可用接收方的 ID 与 description、通信协议和剩余预算告知模型。

消息记录 message_id、session_id、turn_id、call_id、sender、recipient、parent_call_id、内容及时间。调用栈或调用树决定回复返回关系，不依赖消息正文自报身份。

Prompt 负责指导具体协作策略，结构化配置提供其可执行边界。例如 host 可以按需咨询 advisor 和 reviewer；这是一种定义组合，代码不固定其角色或调用顺序。首版串行调度，后续需要时扩展版本化的并行机制。

**7. 复用当前代码：** 保持原有公开接口和测试基线，在外部增加通用定义与对话运行层。

| 当前实现 | 后续处理 |
| --- | --- |
| Gemini、DeepSeek、LLMClient | 继续提供模型适配，共享或按角色选择模型档案 |
| HarnessConfig | 复用外部注入思想；新定义编译为新对话模式的角色设置 |
| DialogueAgent、ReviewAgent、AgentPair | 保留现有双角色审核流程和兼容入口 |
| ReActLoop、ToolRegistry、AnswerTypes | 作为可选工具执行能力保留，新对话模式不强制采用工具流程 |
| 请求隔离、进度及草稿回调 | 复用隔离与回调经验，区分用户回复和协作消息 |
| Langfuse | 保留可选追踪，补充内容采集过滤 |
| 169 项离线测试及隔离安装验收 | 作为不回退的现有能力基线 |

新增对话运行不把所有角色强制变成 DialogueAgent 或 ReviewAgent，也不修改现有 ReAct 动作格式。原有 AgentPair 保留。
2026-11-22已按显式运行策略实现可选 TeamSpec.delivery 并加入 Schema：计算检查和独立内容审核通过后才交付，
有限修订共享原预算与期限。未配置该策略的 reviewer 仍提供普通建议，不能只凭角色名宣称已审核。

**8. 模块组织：** 一个通用发行包加独立的定义数据包即可支撑初期目标。

```text
src/agent_harness/
  providers/                 模型接口、供应商选择与适配
  review/                    原双角色审核流程及配置
  react/                     工具调用循环与响应结构
  tools/                     工具契约和授权注册
  observability/             追踪、诊断、进度与草稿回调
  conversation/
    definitions/             定义、加载、校验、编译与Schema导出
    agents/                  Runner、Factory、Registry与上下文
    execution/               对话运行、动作与严格输出适配
    storage/                 会话、SQLite与快照
    delivery/                交付审核和计算检查
    evaluation/              评测、验收策略和请求账本
    schemas/                 包内生成资源
    events.py / errors.py    事件与错误契约
  cli/                       原命令行入口
schemas/                     供外部使用的生成Schema
examples/definitions/        可替换的定义包
tests/                      自动化测试
```

核心不导入领域模块，也不判断具体角色名。用户定义包不包含任意 Python 执行逻辑；只引用已实现的通用能力。运行时 Schema 资源已纳入 wheel，示例定义包通过源码包或独立目录交付；加载用户外部目录不依赖源码树路径。

**9. 上下文与持久化：** 根据定义执行通用会话管理。

用户可见历史只包含用户发言和最终用户回复。协作记录包含明确发送的请求和答复。ContextBuilder 按各角色 context 字段选择历史，并加入当前请求、必要的协作结果和运行协议。不同会话、轮次与实例的临时状态互相隔离。

对超长历史按预算移除较早完整轮次，保留当前输入和必需协议；当前输入仍然超限时明确报错。没有注册外部工具时，回复不得声称查询了业务数据库或执行了现实业务操作。

SQLite 可保存 sessions、definition_snapshots、agent_specs、turns、messages、agent_calls 和 events。快照包含 TeamSpec、AgentSpec 与解析后的 Prompt，便于配置复现。恢复不重新解释已经修改的外部文件。API Key 不进入快照。

每轮状态区分 running、completed、failed、cancelled、interrupted。重启时将遗留运行识别为 interrupted，恢复已保存会话但不自动重放模型调用。用户可选择重试或继续新一轮。定义中的 schema_version 和实际运行版本记录在快照里。

**10. 预算与异常：** 所有角色共享每轮调用额度和期限。

委托不重置 max_model_calls_per_turn，且受到 max_depth 限制。结构化权限、无效目标、格式错误、网络失败、超时和取消都有独立错误分类。默认不自动重试模型请求。2026-11-22增加宿主显式选择的 protocol_retries=0–3，只恢复未执行的协议拒绝，每次消耗原预算、共享期限并保留独立失败记录；不重试权限、HTTP、网络、超时或存储错误，见[实际实现与验收](MODEL_FAILURE_DIAGNOSTICS.md)。

预算耗尽时结束调度并明确本轮未完成，不能把中间协作者输出冒充入口角色的最终回复。Ctrl-C 取消当前轮次及子调用并返回 CLI；退出保留已保存会话。新模式预算与原有 AgentPair、ReAct 默认值分别配置。

**11. CLI：** 命令围绕定义包、角色和对话。

实现后的目标用法：

```text
agent-harness validate --definition <directory/team.json>
agent-harness inspect --definition <directory/team.json>
agent-harness chat --definition <directory/team.json>
agent-harness chat --session <session_id>
agent-harness run --definition <directory/team.json> --message "我想聊聊最近的作息" --json
agent-harness sessions list
agent-harness sessions export <session_id>
agent-harness runs show <turn_id>
agent-harness doctor --definition <directory/team.json>
agent-harness demo --definition <directory/team.json>
```

validate 不调用模型，定位结构和引用错误；inspect 展示角色列表、入口、协作图与实际配置；chat 经校验和 Factory 初始化后开启交流。交互支持 /help、/agents、/history、/status、/new、/exit。

正常界面显示进度和入口 Agent 的最终回复，诊断模式可查看明确的协作消息与调用关系，不显示私有思维链。初期流式显示以进度为主，避免把动作 JSON 或中间角色消息当作最终回答。现有审核预设保留原有草稿约束。

--json 模式把完整结果写 stdout，进度和诊断写 stderr。doctor 不输出凭据，默认不发付费请求。demo 明确使用确定性模拟模型，不与真实模式自动切换。

**12. 场景示例：** 健康管理与学习辅导均为数据定义包。

健康示例可以定义 host、advisor、reviewer，并声明各自 Prompt、可联系对象和上下文。学习示例实际定义 tutor 与 checker。具体 Agent 名称、数量、职责和允许的边由用户文件决定。

切换定义包可以比较主题、角色组合与协作策略，无需增加领域数据库、业务操作服务或专用 Python 子类。框架正确执行 Schema 不等于模型一定遵循自然语言要求，后者通过真实对话评测单独观察。

**13. 可观察性：** 记录定义与协作实际执行情况。

每轮记录 turn_id、session_id、Agent 和模型名称、定义版本与哈希、调用关系、次数、耗时、结束状态及错误分类。实际 token 用量可获取时记录，不可获取时为空。

支持 definition_loaded、agent_created、agent_disposed、turn_started、agent_delegated、agent_replied、turn_completed、turn_failed、turn_cancelled 等事件。事件记录可观察行为，不要求模型提供私有推理。

会话存储按用户选择保留对话和定义快照，普通诊断日志默认只有元数据。现有 Langfuse 接入需统一过滤完整输入输出采集，外部追踪失败不影响对话运行。

**14. 验收与实施：** 同时检查定义契约、通用运行及模型表现。

| 范围 | 验收重点 |
| --- | --- |
| Schema | 版本、必填字段、未知字段、Prompt text/file 互斥、非法预算或模式 |
| 定义包 | ID 重复、入口缺失、协作者不存在、模型档案缺失、Prompt 引用错误 |
| Factory | 按定义创建独立实例，共享模型不共享上下文，失败清理，按会话释放 |
| 协作 | 按允许的图调度，禁止越权接收方，回复回到调用者，预算和取消有效 |
| 上下文 | 按定义提供历史，角色消息不能覆盖其他系统 Prompt，会话与实例隔离 |
| 持久化 | 定义和 Prompt 快照可复现，外部文件修改不改变旧会话，恢复不自动重放 |
| 场景替换 | 同一 wheel 加载健康与学习定义包，角色及协作关系无需代码改动 |
| 兼容性 | 原有 169 项离线测试、两个示例、公共接口及安装验收继续通过 |
| CLI | 校验、检查、聊天、JSON 输出、异常退出码与进度分流 |

离线测试采用确定性模型替身和临时会话存储，验证真实消息及调度状态。真实模型评测单独检查角色遵循、协作选择、多轮连贯、路由合法性、结束质量、耗时与实际可获取用量。

| 阶段 | 实现内容 | 交付验收 |
| --- | --- | --- |
| P0 | 固化基线、版本管理、AgentSpec / TeamSpec 及 Schema | 当前功能可用，定义边界明确 |
| P1 | Loader、Validator、Compiler、Factory、Registry、单角色 CLI | 用户定义可校验并创建可对话角色 |
| P2 | 历史、上下文策略、定义快照、保存恢复 | 对话和定义可复现，角色上下文隔离 |
| P3 | delegation、协作图执行、调用栈及共享预算 | 多角色按声明关系完成对话 |
| P4 | 诊断、异常、追踪、现有审核模式兼容 | 配置错误和运行问题可定位 |
| P5 | 两个示例定义包、模型评测、文档与独立安装验收 | 相同框架更换定义即可切换场景 |

首个完整版本覆盖 P0–P5。后续按需要扩展已实现并经过校验的通用协作模式，不预设领域业务执行系统。

最终交付包括通用 Python 库及 CLI、版本化 Schema、AgentSpec 与 TeamSpec 示例、Factory、对话协作运行、会话存储、运行检查、测试与评测入口，以及 wheel 和源码包。

发行包版本保持 0.1.0。最终 wheel 包含运行模块及生成 Schema；源码包包含 tests/fixtures、两个定义包、
旧示例、全部 Markdown 文档及验收脚本。外部目录通过显式 --definition 获取，资源读取不依赖源码树。
实际命令和扩展指南见 [PACKAGING.md](PACKAGING.md)，验收结果见 [TEST_REPORT.md](../TEST_REPORT.md)。
