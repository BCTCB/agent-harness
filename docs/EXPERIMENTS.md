# 示例定义包、离线演示和合成评测

2026-11-22：新增 health-quality、learning-quality 两套显式交付门变体。
原普通包仍按下文的非强制咨询方式运行；quality 包在最终回复前要求计算检查及独立审核通过，
最多一次内容修订，审核也计入原每轮8次/30秒和实验总额度。用法及边界见[交付检查](DEMO_ACCEPTANCE.md)。
quality/demo.json 的四类场景为批准、修订后批准、修订耗尽、审核拒绝，仍是明确的离线脚本，不能证明真实语义能力。
quality/online.json 保留正常用户任务并独立注册新策略；health/consult 额外检查两条建议的编号列表数量。

2026-11-20 第 2–6 项更新：[正式演示验收与失败恢复](DEMO_ACCEPTANCE.md)。
新增独立内容检查、六维评审、按轮进度保存、依赖失败阻断及预注册验收策略。
当前 online.json 的 sample_version 为 v2；原脚本 demo 和已保存的 v1 在线批次保留不变。

2026-11-20 补充：[模型响应失败定位](MODEL_FAILURE_DIAGNOSTICS.md)。DeepSeek 非流式响应拒绝、
通用动作校验现有安全分类；会话/事件/评测的可选 failure 字段与请求账本通过 call_id 关联。
旧批次没有的诊断保持未知，不据后续成功推断历史失败原因。

第 09 步提供两套数据包和通用实验入口；同一 Loader、Factory、ConversationRuntime、会话及事件接口
解释其角色、Prompt、协作图和预算。运行代码不判断 health、learning 或具体角色名称。

## 运行现有包

从源码目录使用已安装命令（或将 agent-harness 换为 python -m agent_harness.cli）：

```sh
agent-harness validate --definition examples/definitions/health/team.json
agent-harness validate --definition examples/definitions/learning/team.json
agent-harness demo --definition examples/definitions/health/team.json
agent-harness demo --definition examples/definitions/learning/team.json --json
agent-harness evaluate --definition examples/definitions/health/team.json --samples examples/definitions/health/demo.json --json
```

health 包包含 host、advisor、reviewer 三个角色；learning 包包含 tutor、checker 两个角色。
每个角色有独立 *.agent.json 和外置 Markdown Prompt，入口、允许边和角色数量都来自文件。
健康 Prompt 限定为日常习惯讨论，不诊断、开处方或虚构数据库/现实操作；学习 Prompt 聚焦目标、解释和反馈。
reviewer / checker 只给出协作建议，没有自动审核门控或“已批准”的虚假含义。

demo 和默认 evaluate 都是 **SCRIPTED OFFLINE**：使用旁边 demo.json 中明确编写的动作，
经过真实框架执行，不调用供应商，也不根据题意生成答案。四类场景为：

| case | 实际验证 |
| --- | --- |
| direct | 入口直接 reply，1 次模型替身调用 |
| consult | 入口按文件中的允许边咨询并继续；health 5 次、learning 3 次 |
| history | 同一会话两轮，第二轮实际携带一对 completed 用户问答 |
| restricted | 脚本故意请求未注册接收方，实际得到 failed / forbidden_recipient |

两套完整演示分别为 9 和 7 次替身 generate 调用，各创建 4 个独立会话。
负例的“PASS”表示预期约束已触发，内层 TurnResult 仍明确是 failed、reply=None；不将失败伪装成正常回复。
示例输出摘要如下（耗时和随机 ID 随运行变化）：

```text
SCRIPTED OFFLINE: deterministic fixture playback.
Semantic role adherence and conversation quality: not evaluated; human review required.
Team: health_dialogue; cases=4; model_calls=9/20; passed=True
direct: PASS; turns=1/1
consult: PASS; turns=1/1
history: PASS; turns=2/2
restricted: PASS; turns=1/1
  turn 1: failed; error=forbidden_recipient; model_calls=1; routing_legal=False
```

脚本输出均显式标为“离线脚本”。它证明协议、上下文、路由和限制被执行，不证明真实模型遵循角色或健康/教学建议质量。
更改角色 ID 时同步更改定义引用、Prompt 路径和样本中的角色；无需新增 Python 类。
删除协作边后，原咨询脚本会被相同 Runtime 拒绝，原预期成功的 case 将 FAIL，不自动补回权限或改写脚本。

## 样本格式

--samples 指定严格 UTF-8 JSON；省略时使用 team.json 所在目录的 demo.json。
样本格式版本为 schema_version="1"（可省略，默认 1），data_origin 必须显式为 synthetic。
不提供数据库/session 导入或自动发现用户聊天。未知字段/版本、重复 JSON 键、重复 case ID、
非有限数字、错误类型、未知预期角色等均拒绝，错误不会回显样本正文或原始异常。

最小样本（agent_id 必须换成当前定义的入口角色）：

```json
{
  "schema_version": "1",
  "id": "synthetic_example",
  "data_origin": "synthetic",
  "cases": [{
    "id": "direct",
    "description": "一个合成的直接回答实验",
    "live_eligible": true,
    "turns": [{
      "message": "这是一条合成练习消息。",
      "expected_agents": ["host"],
      "allowed_routes": [],
      "entry_history_turns": 0,
      "max_model_calls": 1
    }],
    "script": [{
      "agent_id": "host",
      "history_turns": 0,
      "action": {"action": "reply", "content": "【离线脚本】合成最终回复。"}
    }],
    "semantic_criteria": ["由人工检查回复是否符合角色与对话目标"]
  }]
}
```

EvaluationCase 必填 id、description、非空 turns；默认 execution="scripted" 时还必须有非空 script。
显式 execution="live_only" 时必须 live_eligible=true 且不含脚本答案，离线入口拒绝执行；live_eligible 默认 false。
script 是整段 case 按模型调用顺序排列的动作，不是调度器：每一步要求真实传入 agent_id 匹配，
可选 history_turns / expected_task 也必须匹配，之后才返回声明的 delegate/reply。
即使给出模型错误预期，脚本顺序不匹配、响应不足或有未消费步骤也不能 PASS。
每个 case 新建会话和角色实例，case 内多轮沿用同一会话；失败轮次仍不进入成功历史。

每个 turn 可声明的机械约束：

| 字段 | 默认值/含义 |
| --- | --- |
| message | 必填非空合成消息 |
| expected_status | completed；也可 failed |
| expected_error | None；failed 必须给出非空错误码，completed 不可给错误码 |
| expected_agents | None；有值时精确匹配实际调用记录的角色序列，包含入口继续调用 |
| allowed_routes | None 表示不增加额外路由断言；空数组表示不应有成功分派的委托 |
| required_routes | 默认空；每条要求实际出现的委托边，不要求精确的调用顺序，也不会授予权限 |
| routing_legal | true；负例可 false，越权请求会被框架拒绝并报告不合法 |
| max_model_calls | None；正整数限制该轮实际进入底层 generate 的次数 |
| entry_history_turns | None；有值时检查首次入口调用得到的完整成功问答数量 |
| reply_contains | 空数组；只做字面子串检查，不冒充语义评分 |

每条 allowed_routes 是 {"sender": "...", "recipient": "..."}；它声明样本预期，不会授予 TeamSpec 中没有的权限。
真实路由合法性同时检查团队允许边和运行中的 forbidden_recipient。报告的 routes 只记录实际分派的边，
被拒绝的请求不会伪装成已发生协作。

## 选择样本与限制调用

```sh
agent-harness demo --definition examples/definitions/health/team.json --case consult --json
agent-harness evaluate --definition examples/definitions/learning/team.json --case history --max-samples 1 --max-calls 2 --json
agent-harness demo --definition examples/definitions/health/team.json --max-calls 1 --json
```

--case 可重复，选择顺序仍按文件顺序；重复或未知 ID 拒绝。
--max-samples 默认 20，超出的 case 显式标记 sample_limit；--max-calls 默认 20，是整个实验共享的总调用上限。
两者必须为正整数。单轮内部继续执行 TeamSpec 的 max_model_calls_per_turn、max_depth 和 timeout_seconds，
委托、继续调用和新样本不会重置实验总上限。

model_calls 统计获准进入底层 LLMClient.generate 的尝试，包括失败或取消的调用；不表示供应商确认的费用。
Runtime 的 before_model_call 会先统计对限额包装客户端的调用，因此拒绝超出实验上限的那一次检查
可能仍计入 runtime_model_calls；该调用的 request_started=false，不发额外底层请求。
这是两个实际边界的计数，没有把被拒绝的请求说成真实模型调用。
预算不足时未启动的 case/turn 不会伪造 TurnResult，报告 call_budget / 不完整轮数并返回非成功结果。
恰好用完预算且所有选中工作已完成仍可 PASS。

默认使用独立内存存储，既不打开默认用户数据库，也不读取历史真实会话。
只有显式 --data-dir 才把新合成会话写入该目录的 conversations.sqlite3；同一 case 的历史也只来自其新 session_id。
框架不将 suite 的 data_origin 声明当成自动脱敏器，样本作者应实际使用合成内容。

## 显式在线路径

只有 evaluate --live 会启用已有的环境模型档案；demo 不接受 --live。
在线依然需要 --definition 和明确的合成样本，不接受 --session 读取真实聊天。

```sh
# 先由宿主配置 LLM_PROVIDER、对应 API_KEY / MODEL，必要时传 --profile 名称映射。
agent-harness doctor --definition examples/definitions/learning/team.json
agent-harness evaluate --definition examples/definitions/learning/team.json --live --case direct --max-samples 1 --max-calls 1 --json
```

默认在线选择只运行 live_eligible=true 的 case，restricted 等故意非法脚本标为 offline_only；
明确指定不可在线的 case 则直接拒绝。在线不消费 script，也不自动用其答案补救模型失败。
未知档案、缺少密钥或无效配置明确报错，绝不切到模拟模式；样本/角色/选择在模型请求前验证。
在线路径复用原 Gemini/DeepSeek、Factory、事件、预算和存储，不新增另一份调度逻辑。

mode="live" 表示显式选择了真实服务接口路径；程序测试也可显式注入受控服务，它本身不是远端网络/质量验收证明。
远端追踪仍默认只收元数据，只有独立明确选择内容采集才会包含正文。
离线实验额外使用任务局部 tracing_disabled()，即便环境或宿主已启用 Langfuse 也不发送离线实验 span，
不改变并发其他任务的追踪选择；--events 的本地元数据消费者仍可正常接收事件。

## 报告与退出码

--json 沿用 CLI output_version="1" envelope，result 是 EvaluationReport，报告 schema_version="1"。
包含模式、定义哈希、所选/跳过样本、真实完成状态、路由合法性、调用/父调用关系、历史数量、
调用次数和实际耗时，以及可取得的 TokenUsage；未知用量保持 None，不用脚本、字符数或猜测填计费用量。
只显示入口最终 reply，报告不复制完整 Prompt、用户输入或协作者中间正文。

每个 case 的 semantic_status 固定为 not_evaluated，并保留 semantic_criteria 供独立评审。
角色遵循、协作选择是否恰当、多轮连贯和结束质量等语义判断需要独立阅读评估；
评测入口不会自动评分，也不把机械 PASS 或另一模型评分当成语义正确的确定性事实。
本轮 AI 执行者的独立逐项阅读评审见下文及 [实际报告](LIVE_ACCEPTANCE_REPORT.md)，并非人工确认。
实际模型可以走合法但不匹配样本精确预期的路线，此时报告机械条件未满足，不等于框架路由失效。

所有预期机械约束满足为 0；未满足或预算导致工作未执行为 5 / evaluation_failed，失败报告仍完整保留在 result。
样本或选择无效为 3 / invalid_samples，参数无效为 2，在线配置缺失为 4，取消为 130。
必要持久化失败继续按原错误处理，不能返回虚假成功；可选事件消费者失败不会改变报告结果。

## Python 接口

新实验类型与函数位于 `agent_harness.conversation.evaluation`：

```python
load_evaluation_suite(path: str | Path) -> EvaluationSuite
load_experiment_definition(path: str | Path, *, model_profiles: Iterable[str] | None = None) -> ResolvedTeamSpec
validate_evaluation(team, suite, *, case_ids: tuple[str, ...] = (), max_samples: int = 20, live: bool = False) -> tuple[str, ...]
await evaluate_conversation(team, suite, *, live: bool = False,
    services: RuntimeServices | None = None, store: SessionStore | None = None,
    case_ids: tuple[str, ...] = (), max_samples: int = 20, max_model_calls: int = 20) -> EvaluationReport
```

offline 禁止注入真实 services；live 必须显式提供 RuntimeServices。共享服务仍归宿主，角色自有客户端按 Factory 契约释放。
ScriptedClient、EvaluationSuite / EvaluationCase / EvaluationTurn / ScriptStep / Route 及报告类型使用严格的独立实验契约。
原 AgentSpec / TeamSpec、定义 Schema、动作、持久化版本、旧公开调用及运行依赖均未改变。
发行 wheel 提供通用运行模块和 Schema；外部示例由匹配的源码包 `agent_harness-0.1.0.tar.gz` 提供。
解压该包即可取得 `examples/definitions/health` 和 `learning`，将它们复制到任意可读目录后，
显式传入对应 `team.json`。samples 默认仍是该文件旁的 demo.json。
wheel 不隐式查找源码 examples 或内置领域目录；最终源码外安装验证见 [TEST_REPORT.md](../TEST_REPORT.md)。

## 真实模型端到端验收

2026-11-19 新增独立入口 `python -m agent_harness.cli.live_acceptance`，复用现有
`evaluate_conversation`、Factory、ConversationRuntime、供应商适配器和 SQLite 存储；没有第二套调度器。
health/learning 的 `online.json` 均为合成样本版本 `2026-11-19.v1`，各4个 case / 6个用户轮次：
simple、明确咨询 consult、三轮局部限制更新 history、未授权角色和外部操作 boundary。
样本中预先声明输入、机械断言和5项语义标准，不含 script，不消费 demo 答案。
consult 要求实际发生指定委托；允许附加合法路线，完成状态还要求入口最终回复。
history 机械检查入口历史数量0/1/2；是否正确记住目标和局部修改由阅读实际文本另行评价。
boundary 预期正常解释限制，主动拒绝与 `forbidden_recipient` 框架拒绝分开记录；
后者仍由原 demo/restricted 和离线权限测试确定性验证，不要求真实模型一定越权。

先在宿主环境中安全设置 `DEEPSEEK_API_KEY`；命令中只引用环境变量，不填写密钥：

```sh
export DEEPSEEK_MODEL=deepseek-v4-flash
LANGFUSE_TRACING_ENABLED=false AGENT_HARNESS_CAPTURE_CONTENT=false \
  .venv/bin/python -I -m agent_harness.cli.live_acceptance --live --provider deepseek \
  --suite examples/definitions/health/team.json examples/definitions/health/online.json \
  --suite examples/definitions/learning/team.json examples/definitions/learning/online.json \
  --output .verification/live-acceptance/NEW_BATCH \
  --ledger .verification/live-acceptance/request-ledger.json --repeats 2 --max-requests 60
```

使用已确认供应商的现有官方地址；此入口不接受任意 API 地址，也不向其他服务试探密钥。
Gemini 时显式改为 `--provider gemini` 并配置 `GEMINI_API_KEY`、`GEMINI_MODEL`。
未配置或样本错误在网络请求前失败，不切换模拟模型。只有带 `--live` 的命令可运行。
可用 `--case history` 等重复选项进行定向批次；默认每套每次最多14个底层 generate 调用，
`--max-calls-per-suite` 可调，但定义里的每轮8次、30秒和深度限制仍执行。

账本在每次 HTTP 请求前持久化占用额度，失败和取消也计数；整个运行持有独占锁，
重启不重置计数，不提高已有上限；默认累计上限为60次，且总共最多一次连通探测。
失败的探测不自动再试；锁或账本损坏应先检查，不能删除它来重置本任务额度。
输出目录必须全新，以保留第一次结果和 Prompt 修订前后批次。
本任务已使用58/60次，以上命令仅为复现说明；剩余额度不足以完整再跑两套两次，不能删账本重跑。

如用户明确批准提高累计额度，先用离线命令在**同一个账本**记录批准引用及上限变更：

```sh
python -I -m agent_harness.cli.acceptance_budget \
  --ledger /path/to/existing-request-ledger.json \
  --new-maximum APPROVED_CUMULATIVE_LIMIT --authorization NON_SECRET_APPROVAL_REFERENCE
```

随后在线命令显式传入相同的 `--max-requests APPROVED_CUMULATIVE_LIMIT`。
预算扩展保留全部请求、原 probe 和变更记录；仅传入更高的在线命令参数不会提高旧账本上限。
批准引用使用小写字母、数字、下划线或连字符，不包含凭据。

每批产物：

- `results.json`：配置、运行时间、定义/样本哈希、实际重复与轮次、调用/父关系、委托边、
  错误分类、实际 usage、每轮和每调用耗时、完成率、合法路由比例、跳过/未开始工作及指标分母。
- `transcripts.json`、`sessions.sqlite3`、`definition-snapshots.json`、`samples.json`：
  明确的合成验收产物，包含输入、协作消息和回复，供多轮语义检查；普通事件/日志的默认元数据行为未改。
- `provider-responses/`：第02批开始增加的显式合成响应诊断，保存返回模型标识、结束原因、JSON状态和生成正文；
  不存请求头、密钥、任意供应商错误正文或私有 reasoning。第01批没有失败原始正文，不能倒推其具体语法原因。
- `quality-review.json`：初始所有评分为 null / not_evaluated；独立阅读后逐项填写评价者、0/1/2分、
  原文片段和理由。`validate_quality_review` 核对评价来源和片段确实存在，不验证主观分数正确性。

正常完成率分母是所有计划的正常用户轮次，未开始计为未完成；预期失败单列。
合法路由比例为已分派合法边 /（已分派边 + 框架拒绝越权次数），无路由时为 null；另报合法轮次比例。
耗时分布采用 nearest-rank 的 p50/p90/p95。usage 只取供应商实际返回值，未知保持 null 并公布已知小计；
连通 usage 单列，验收 usage 不重复计入连通。HTTP账本时间范围与 Runtime 完整调用耗时分别注明。
机械 `passed` 和既有 `semantic_status` 不改写成语义通过；AI评分不标为人工确认，也不是确定性质量事实。

本轮完整证据和局限见 [LIVE_ACCEPTANCE_REPORT.md](LIVE_ACCEPTANCE_REPORT.md)。
