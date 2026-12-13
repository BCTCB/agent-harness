# 事件、诊断和追踪内容策略

第 08 步统一定义加载、角色生命周期、轮次和协作事件，复用现有 Langfuse / OTel 追踪。
普通事件只携带元数据。会话明确保留的 Prompt、用户问答和协作 trace 仍由 SessionStore 管理，
不因开启追踪而自动上传。没有新增领域逻辑、自动审核、后台任务或模型调用重试。

## 接入

```python
from agent_harness.conversation import ConversationRuntime, EventEmitter, RuntimeServices, load_definition

records = []
events = EventEmitter([records.append])
services = RuntimeServices({"default": client})
team = load_definition("/path/to/team.json", model_profiles=services.profile_names, events=events)
async with ConversationRuntime(services, events=events) as runtime:
    session = await runtime.create_session(team)
    result = await runtime.respond(session.session_id, "一条消息")
```

`EventEmitter(consumers=(), *, trace=True)` 接受短小、同步的可选消费者，按注册顺序调用。
事件严格且冻结，model_dump() 返回独立数据；不能借修改事件改变调度。
消费者异常（包括主动抛出的 CancelledError）被隔离，警告不记录异常文本/堆栈。
异步消费者在注册时拒绝；误返回的 coroutine 会关闭且不调度，递归发事件受到限制。
消费者必须不阻塞，也不能代替必要持久化；其同步执行时间仍占用所在请求的实际时间。

trace=True 通过现有 observation 适配器发送元数据事件；是否真正启用 SDK 仍由现有 Langfuse 配置决定。
trace=False 仅关闭该 emitter 的事件 span，不禁用 Runtime/供应商本身的追踪；全部追踪可由
LANGFUSE_TRACING_ENABLED=false 关闭。没有消费者且未配置追踪时不需要外部服务。

`event_context(events, **fields)` 可将同一个 emitter 绑定到直接使用 Compiler / Factory 的代码。
Runtime 的 events 参数可显式选择 emitter，否则沿用创建 Runtime 时的当前上下文。
这些上下文使用 ContextVar，覆盖 await / wait_for 子调用并在退出时恢复，不共享并发会话的角色状态。

CLI 用 `--events` 将普通元数据事件以每行一个 JSON 写入 stderr，正常最终回复或单个结果 JSON 仍写 stdout：

```sh
agent-harness run --definition /path/to/team.json --message "一条消息" --json --events --data-dir /path/to/data
agent-harness chat --session SAVED_SESSION_ID --events --data-dir /path/to/data
```

该开关不输出任务、完整 Prompt 或协作正文。查看用户明确保存的协作内容继续使用
`runs show <turn_id>` / `sessions export <session_id>`；这些显式查询不提供供应商私有思维链。

## 事件契约与实际边界

ConversationEvent 的 event_version="1" 是事件 Schema 版本；definition_version="1" 对应定义版本。
所有字段严格校验、禁止未知字段。适用时携带：

- event_id、kind、created_at（UTC），definition_hash、team_id。
- session_id、turn_id、agent_id、instance_id、call_id、parent_call_id、previous_call_id、frame_id、recipient。
- model_profile、prompt_hash、source、elapsed_seconds、status、error_code。
- model_calls、model_called、persisted、usage。

没有 Prompt、task、content、API Key 或 reasoning 字段。prompt_hash 是该角色完整原始 Prompt UTF-8 的 SHA-256，
区别于包含其他配置的 Agent/Team 内容哈希。source 使用已有 DefinitionSource，只包含定义/Prompt 来源路径，
不读取路径引用的内容；从数据库恢复时来源已按第 06 步规则排除，因此 source=None，不伪造本机文件。
不适用或无法获得的身份/用量为 None；不生成虚构调用来补齐字段。

| kind | 实际触发边界 |
| --- | --- |
| definition_loaded | 成功编译后：一条团队事件及每个角色一条；快照恢复校验通过后亦报告完整定义已加载 |
| agent_created | Factory 实际创建 AgentRunner，包含真实 instance_id；没有发模型请求 |
| agent_disposed | 每个角色自有资源释放成功或失败；幂等关闭只触发一次，失败带 agent_lifecycle_error |
| turn_started | SessionStore.begin_turn 已成功，模型请求之前 |
| agent_started | 调度到一条真实调用记录，进行上下文预检和模型调用；此时 model_called=False 表示尚未请求 |
| agent_delegated | 动作、权限、目标、预算、深度及活动栈校验通过，并实际建立子帧 |
| agent_replied | 合法当前调用 reply 已由调度器接收；子角色只返回直接调用者 |
| agent_failed / agent_cancelled | 已开始调用的失败/取消终止；补齐异常分支，不把失败路由当作已委托 |
| turn_completed / turn_failed / turn_cancelled | 本轮对应状态的存储完成后；持久化失败改报 turn_failed / storage_error 且 persisted=False |

单次模型调用使用 call_id，逻辑帧使用 frame_id；同一角色继续调用通过 previous_call_id 关联，
委托父关系使用 parent_call_id，与已保存 Turn.calls 一致。终止事件的 elapsed_seconds 使用 monotonic 实际耗时，
角色释放事件的耗时表示实例生命周期；初始创建/加载事件没有假定耗时。

`conversation.turn -> conversation.agent -> gemini/deepseek.generate` 是模型执行的 OTel span 层级。
串行模型调用的 agent span 可以是同一个 turn 的子节点；跨模型调用的逻辑委托树由上述稳定 ID 明确描述。
旧 `review.input/output -> gemini/deepseek`、`dialogue.draft/revise -> tool` 层级及 user/session/requestId 关联继续保留。

agent_replied 只表示当前调用返回，不能证明入口结果已保存或已发布；必须看 turn_completed。
`reviewer` 只是定义中的角色名，事件没有 approved 字段，不自动增加审核门控或声称已审核。
旧 AgentPair 的输入/输出审核、修订和只交付批准内容的行为保持不变。

## 真实用量与失败定位

TokenUsage 包含 input_tokens / output_tokens / total_tokens，均为可空的非负整数。
Gemini 读取实际响应的 usageMetadata，DeepSeek 读取实际响应的 usage；流式路径也读取 usage-only 帧。
只保留供应商报告且类型有效的字段，0 是有效值，布尔、负数和数值字符串被忽略；没有用量时 usage=None。
同一调用中后续报告只更新已报告字段，不估算缺失 total、不将字符数当 token、不生成费用。
普通模型替身没有提供这一通道时也保持 None。

用量通过单次 capture_model_usage 上下文传递给调用终止事件及生成 span；不会跨角色调用或会话累计共享。
现有 LLMClient.generate 仍返回 str，供应商公开接口及动作 Schema 不变，动作 JSON 中的自报 usage 不会成为计费用量。
统一事件本身不自动写入数据库；需要保留时由调用者明确选择消费者或收集 --events 输出。
SQLite 的 events 表仍保存原最小存储生命周期元数据，不声称已经迁移为完整事件归档或恢复过程检查点。

TurnResult / Turn 增加可空 `error_agent_id`、`error_call_id`，定位失败角色及真实调用。
若在下一条调用创建前额度耗尽，可有角色而 call_id=None；尚未开始的调用不会伪造 ID。
成功/running 不得带错误定位，Turn 校验定位必须匹配自己的调用记录；历史记录缺失新字段时默认 None。
SQLite 记录的 JSON 由原数据模型自动读取，未改变数据库迁移版本或定义 Schema。
CLI JSON 的 result 带这两个可选字段，文本错误也显示可用的角色/调用 ID；输出版本仍为 1，退出码不变。

消费者和追踪服务都是可选诊断；其故障不会改变回复或替代模型错误。
SessionStore 的 begin/finish 是必要操作，失败仍然抛错或保存 storage_error，不能发出已可靠完成事件。
persisted=True 仅表示对应 SessionStore 操作确认成功；默认内存后端仍没有跨进程耐久性，SQLite 则在事务提交后报告。
persisted=False 表示没有确认终态已存储，不应据此发布成功回复。进程直接终止时未提交事件无法补发，
重启中断规则继续按第 06 步执行，不自动重放模型调用。

## 追踪内容采集开关

Langfuse 的启用配置不变，但开启 SDK **不再默认上传输入输出**。
`AGENT_HARNESS_CAPTURE_CONTENT` 默认 false；只有明确设为 true/1/yes/on 才请求采集正文。
也可由宿主在一个请求的上下文中选择：

```python
from agent_harness.observability import capture_content

with capture_content(True):
    result = await runtime.respond(session_id, message)
```

ContextVar 覆盖环境开关且隔离并发任务。每个 observation 在创建时固定本次决定，
后续 update 不会因嵌套上下文临时开启内容采集而泄露原本关闭的 span。
这些过滤只影响追踪副本，不改实际模型输入、对话结果、会话内容或业务审核。

同一个 filter_attributes 覆盖 observation 创建、update 及 trace_attributes 传播：

- 默认移除 input/output 和 Prompt 绑定，元数据只保留明确的 ID/版本/哈希/状态/用量等允许项；
  source 只允许路径字段，usage 只允许计数，模型参数只允许数值设置和受支持的 thinking 模式。
- 开启正文采集后，仍递归过滤 api_key、authorization、password 等凭据字段和 reasoning/thought 字段，
  删除私有推理结构；JSON 字符串同样检查，不调用任意对象的 repr 暴露内部客户端。
- 对已知 API Key 等环境秘密值和常见 Bearer/密钥赋值文本做替换；SDK 故障只记录固定警告，
  不再通过 exc_info 或异常字符串上传/打印凭据、敏感服务器响应。
- 供应商适配器继续在模型文本进入草稿或追踪前排除 Gemini thought 部分和 DeepSeek reasoning_content。

这是明确字段和已知凭据的过滤，不是任意自由文本的敏感信息分类器。
调用者不应把凭据放进 Prompt/对话或把正文冒充身份元数据；显式保留的本地会话正文不经过追踪内容开关改写。
原有需要检查完整输出的追踪测试仅显式开启正文采集，全部原断言保留；新增测试独立验证默认过滤和并发隔离。

## 主要接口

```python
# agent_harness.conversation
EventEmitter(consumers: Iterable[Callable[[ConversationEvent], None]] = (), *, trace: bool = True)
EventEmitter.emit(kind: EventKind, **fields) -> ConversationEvent | None
event_context(emitter: EventEmitter | None = None, **fields)
ConversationRuntime(..., events: EventEmitter | None = None)
SpecCompiler.compile(definition, *, model_profiles, events: EventEmitter | None = None) -> ResolvedTeamSpec
load_definition(team_path, *, model_profiles, events: EventEmitter | None = None) -> ResolvedTeamSpec
TokenUsage(*, input_tokens: int | None = None, output_tokens: int | None = None, total_tokens: int | None = None)

# agent_harness.observability
capture_content(enabled: bool)
content_capture_enabled() -> bool
filter_attributes(attributes: dict, *, capture: bool | None = None) -> dict
capture_model_usage() -> Iterator[UsageCapture]
record_model_usage(*, input_tokens=None, output_tokens=None, total_tokens=None)
```

第 09 步已增加[数据定义包、demo 和合成评测](EXPERIMENTS.md)，离线模式使用任务局部 tracing_disabled() 禁止外部追踪。
EventEmitter.with_consumer(consumer, *, trace=None) 可保留现有消费者并增加实验元数据收集器。
没有新增运行依赖；真实远端追踪/模型质量仍需单独显式验证。

## 2026-11-20 补充：模型失败诊断

AgentCall、ConversationEvent 和评测 CallReport 增加可选 `failure`，默认 None。
agent_failed / turn_failed 事件保留固定 stage/reason、可选数字位置和白名单字段路径，
与 session_id / turn_id / call_id 关联，不附异常原文或响应正文。
历史无诊断记录仍可读取；供应商与各解析阶段的覆盖范围见[模型响应失败定位](MODEL_FAILURE_DIAGNOSTICS.md)。
