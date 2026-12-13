# 第 04 步：上下文和单 Agent 多轮对话

`ConversationRuntime` 从团队的 `entry_agent` 开始每轮调用，通过 Factory 为每个会话创建独立 Registry。
入口的合法 `reply` 完成本轮；运行结果包含会话 ID、轮次 ID、明确状态和回复或固定错误说明。
内存存储已可实际使用，模型可注入现有 Gemini、DeepSeek 或明确的离线实现。
第 05 步已扩展为[串行多 Agent 委托](DELEGATION.md)，下面的会话和状态接口继续适用。
第 06 步已增加 [SQLite 持久化与恢复](SESSION_PERSISTENCE.md)，默认内存模式保持兼容。
第 08 步增加[统一事件、失败定位与追踪过滤](EVENTS_AND_OBSERVABILITY.md)。

## 使用

以下代码放在异步函数中，`client` 是宿主提供的 `LLMClient`。运行模式不会自动降级为模拟模型。

```python
from agent_harness.conversation import ConversationRuntime, RuntimeServices, load_definition

services = RuntimeServices({"default": client})
team = load_definition("/path/to/definitions/team.json", model_profiles=services.profile_names)
async with ConversationRuntime(services) as runtime:
    session = await runtime.create_session(team)
    first = await runtime.respond(session.session_id, "我想讨论一个问题。")
    second = await runtime.respond(session.session_id, "结合刚才的回答继续说明。")
    if second.status == "completed":
        print(second.reply)
    else:
        print(second.error_code, second.error_message)
    turns = await runtime.store.list_turns(session.session_id)
```

共享客户端由宿主关闭；自有资源档案的用法和初始化回滚见 [Factory 说明](CONVERSATION_AGENTS.md)。
创建会话不调用模型。关闭会话或 Runtime 会取消活跃操作、关闭其 Registry，自有资源按既有契约释放一次。
内存记录仍可读取；Runtime 不销毁宿主传入的存储。可选 SQLite 后端见第 06 步说明；尚无 CLI 或后台任务。

## 轮次、失败和取消

- `running`：已开始，尚无回复、错误或结束时间。
- `completed`：合法入口 reply 已保存，必有非空回复和结束时间，没有错误。
- `failed`：必有错误分类、固定说明和结束时间，`reply=None`。
- `cancelled`：必有 `error_code="cancelled"` 和结束时间，`reply=None`。
- `interrupted`：第 06 步在重启时识别遗留 running，必有中断错误和结束时间，`reply=None`，不自动重放。

是否完成只由动作和状态转移决定，不检查自然语言中是否出现“完成”。
成功完成的终态是存储提交点，不重复执行模型请求或终态写入。
`TurnResult` 类型可描述上述状态；`respond()` 正常返回只会是 completed 或 failed。

第 05 步起，合法 `delegate` 会调用已注册且允许的协作者，协作者 reply 返回直接调用者，
调用者继续生成，直到入口给出最终 reply。子角色正文不直接成为用户回复或成功历史。
未知或无权限接收方明确失败，规则和预算边界见[委托说明](DELEGATION.md)。

已有轮次中的模型错误、格式失败、超时、字符超限等返回 failed TurnResult。
`error_code` 包括 `context_budget_exceeded`、`timeout`、`invalid_action`、`forbidden_recipient`、
`not_configured`、`model_unavailable`、`model_error`、`agent_registry_error`、`invalid_input`、`internal_error`。
第 05 步增加 `model_call_budget_exceeded`、`delegation_depth_exceeded`、`delegation_cycle`。
第 06 步增加 `storage_error`，表示正常结果无法提交；数据库仍不可写时直接抛出存储错误。
说明来自固定分类，不包含模型原文、异常细节或凭据。

任务取消向上传播 `asyncio.CancelledError`；已开始的轮次先记为 cancelled。
取消的操作不返回普通助手回复，后续成功历史不包含该轮用户输入或未完成输出。
取消后可以通过 `store.list_turns()` / `store.get_turn()` 查询实际终态。
轮次开始前的空白/错类型输入、未知或已关闭会话、存储拒绝等直接抛出输入或存储异常，不伪造轮次结果。

## 会话并发和关闭

同一会话至多一个活跃轮次，第二个请求立即抛出 `SessionBusyError`，不会新增轮次或发模型请求。
不同会话可并发，使用各自的 Registry、定义快照及成功历史；可以共享模型客户端和 Factory 服务。
Registry 不跨会话复用同一个 AgentRunner，稳定角色 ID 对应不同实例 ID。

Runtime / Registry 关闭先阻止新操作，再取消并等待本次操作结束；不会等待调用者整个任务退出，
以避免调用者同时退出 `async with` 时出现循环等待。关闭请求被取消时，独立清理仍继续，
可再次 `await aclose()` 等待；重复关闭不重复释放资源。

## 上下文选择和字符计数

Runner 每次调用都经过 `ContextBuilder`，包含直接调用 Runner 的路径。
`AgentCallInput` 支持 `history: tuple[HistoryTurn, ...] = ()`，默认值保持旧调用兼容。
`HistoryTurn(user, assistant)` 只表达一对完整的用户发言和最终回复，均为非空字符串。
第 05 步增加默认空的 `delegation_results`，只有当前帧明确咨询得到的请求/回复，不受历史 none 策略排除。

- `history=user_visible`：Runtime 仅从**当前会话的 completed 轮次**构造问答对，按开始顺序提供。
- `history=none`：不读取成功历史，ContextBuilder 也会忽略调用者显式传入的 history。
  当前任务、必要协议、运行元数据和明确传入的协作消息仍保留。
- 在预算内保留连续的最新完整轮次后缀，移除较早完整问答对；不截断句子或只保留半轮。
  如果最新旧轮次本身过大，则丢弃全部旧历史，不越过该轮去挑选更早内容。
- 用户输入、历史和协作正文都在数据载荷中；系统指令仍是对应角色原始 Prompt 加最小协议。
  不把任何消息正文转换为 system 指令，也不自动共享其他角色记录。
- 当前请求、显式消息、Prompt、必要协议和权限目录不可裁剪；它们独立超限时在请求模型前抛出
  `ContextBudgetExceeded(required_chars=..., max_chars=...)`，Runtime 记录失败且无普通回复。

`max_chars` 的精确定义为以下三个逻辑输入字符串的 Python `len()` 之和：

1. `resolved_spec.prompt + "\n\n" + ACTION_PROTOCOL`。
2. 模型数据载荷的规范 JSON，包含角色 ID、当前 task、显式 messages、有效 recipients、budget，
   以及保留后的 history 和当前帧 delegation_results（空集合时省略相应键）。
3. 本次动作响应 Schema 的规范 JSON，计入一次。

规范 JSON 使用 `ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False`。
计数包含键名、标点和 JSON 转义字符；非 ASCII 字符按 Python Unicode 字符计数。
它不是 UTF-8 字节数或模型 token 数，也不包含供应商 HTTP 包装、头部、凭据和适配器额外说明。
因此这是框架确定性的逻辑输入预检预算，不声称是供应商精确上下文窗口计量。

`PreparedContext` 冻结保存 instruction、规范 payload/schema JSON 和保留历史轮数；
`.data` / `.schema` 返回独立字典，修改副本不会改变已准备内容。

## 接口

均可从 `agent_harness.conversation` 导入：

```python
ConversationRuntime(
    runtime_services: RuntimeServices, *, store: SessionStore | None = None,
    factory: AgentFactory | None = None, clock: Callable[[], datetime] | None = None,
    monotonic: Callable[[], float] | None = None, id_factory: Callable[[], str] | None = None,
    events: EventEmitter | None = None, protocol_retries: int = 0,
)
await ConversationRuntime.create_session(team: ResolvedTeamSpec) -> Session
await ConversationRuntime.respond(
    session_id: str, message: str, *, messages: tuple[CollaborationMessage, ...] = (),
    content_checks: tuple[ContentCheck, ...] = (),
) -> TurnResult
await ConversationRuntime.close_session(session_id: str) -> None
await ConversationRuntime.aclose() -> None

ContextBuilder.build(
    spec: ResolvedAgentSpec, request: AgentCallInput, *, recipients: tuple[RecipientInfo, ...] = (),
) -> PreparedContext
HistoryTurn(*, user: NonBlankText, assistant: NonBlankText)
```

默认 wall clock 为 UTC `datetime.now(timezone.utc)`，默认计时为 `time.monotonic()`，ID 使用 UUID。
`protocol_retries` 范围为0–3，默认0。显式开启后，只重试未执行的 content_json/action_schema 拒绝，
每次尝试单独记录且继续消耗原预算、共享原期限；不会重放已完成子调用。
恢复模式在预算不足以完成新委托及返回活动父帧时仅提供 reply。
权限、网络、HTTP、超时及存储错误不重试；详见[稳定性与恢复](MODEL_FAILURE_DIAGNOSTICS.md)。
注入 wall clock 必须返回带时区的 datetime；注入 monotonic 必须返回有限、单调的秒数。
测试可用确定性时钟、ID 和模型，不需要长时间等待。
`timeout_seconds` 从轮次开始计时，等待历史及模型请求受剩余期限限制，返回后再次核对截止时间。
存储接口要求短小、原子操作；SQLite 的线程、事务、锁等待及关闭规则见[持久化说明](SESSION_PERSISTENCE.md)。

## 数据模型和存储边界

```python
Session(*, session_id: NonBlankText, team: ResolvedTeamSpec, created_at: AwareDatetime, closed: bool = False)
TurnResult(*,
    session_id: NonBlankText, turn_id: NonBlankText, status: TurnStatus, started_at: AwareDatetime,
    finished_at: AwareDatetime | None = None, reply: NonBlankText | None = None,
    error_code: NonBlankText | None = None, error_message: NonBlankText | None = None,
    model_calls: int = 0,
    error_agent_id: RoleId | None = None, error_call_id: NonBlankText | None = None,
)
Turn = TurnResult + user_message: NonBlankText + calls: tuple[AgentCall, ...] = () + messages: tuple[ConversationMessage, ...] = ()
Turn.result() -> TurnResult
```

2026-11-22：Turn新增默认空 content_requirements 和 delivery_checks 审计字段，公开 TurnResult不含未批准草稿或审核反馈。
TeamSpec.delivery显式启用时，入口最终reply先经过计算检查及独立审核，只交付获准的精确文本；
审核、协议恢复和有限修订共享同一轮预算/期限。content_checks不能用于未启用交付门的会话，防止调用方误以为已经校验。
详见[交付门与示例](DEMO_ACCEPTANCE.md)。

模型严格、冻结并校验状态一致性，不包含活跃客户端或 API Key。失败轮次保留用户输入和安全错误元数据，
不会把未完成的模型回答存成最终 reply 或成功历史。第 05 步将合规动作及协作消息作为独立诊断 trace 保存，
正常 TurnResult 不包含 trace。存储读取返回不可变记录或元组，序列化结果不能改写内部记录。

`SessionStore` 为可替换的异步 Protocol，`InMemorySessionStore` 是完整默认实现：

```python
await store.create_session(session: Session) -> None
await store.get_session(session_id: str) -> Session
await store.close_session(session_id: str) -> None
await store.reopen_session(session_id: str) -> Session
await store.list_sessions() -> tuple[Session, ...]
await store.begin_turn(turn: Turn) -> None
await store.finish_turn(turn: Turn) -> None
await store.get_turn(turn_id: str) -> Turn
await store.list_turns(session_id: str) -> tuple[Turn, ...]
```

每次修改必须原子完成，取消不能留下半次修改；begin_turn 必须拒绝已有活跃轮次，
finish_turn 只允许 running 到一个终态且保留原会话、用户消息和开始时间。
内存实现以单个事件循环内不让出的修改完成该保证，不声称跨进程或线程并发安全。
第 06 步提供 SQLite、遗留 running 识别及快照完整性校验，详见[持久化说明](SESSION_PERSISTENCE.md)。
Runtime 操作它创建或通过 `restore_session(session_id)` 显式恢复 Registry 的会话。
