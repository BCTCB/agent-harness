# 第 05 步：串行委托、调用关系与共享预算

`ConversationRuntime.respond()` 现已执行版本 1 的 `delegation` 模式，使用前四步的定义、Factory、
Registry、ContextBuilder 和内存 SessionStore。角色、数量、Prompt 和允许边仍完全来自定义。
新阶段没有新增 AgentSpec / TeamSpec 字段、Schema 版本、依赖或 CLI 命令。

## 使用

入口保持不变，宿主注入实际 LLMClient 或明确的离线模型：

```python
from agent_harness.conversation import ConversationRuntime, RuntimeServices, load_definition

services = RuntimeServices({"default": client})
team = load_definition("/path/to/definitions/team.json", model_profiles=services.profile_names)
async with ConversationRuntime(services) as runtime:
    session = await runtime.create_session(team)
    result = await runtime.respond(session.session_id, "需要讨论的问题")
    if result.status == "completed":
        print(result.reply)  # 仅入口最终回复
    else:
        print(result.error_code, result.error_message)
    print(result.model_calls)
    turn = await runtime.store.get_turn(result.turn_id)
    for call in turn.calls:  # 显式诊断，不混入正常用户回复
        print(call.agent_id, call.call_id, call.parent_call_id, call.previous_call_id, call.depth, call.status)
```

模型按 Prompt 与动作 Schema 选择 reply 或 delegate；框架不固定角色名或调用顺序。
例如定义允许 cedar → otter / finch，模型可以执行
cedar 委托 otter → otter 回复 → cedar 继续并委托 finch → finch 回复 → cedar 最终回复，
总计五次模型调用。给角色起名 reviewer 不会自动触发强制审核。

## 帧与返回

- 入口建立深度 0 的逻辑调用帧。delegate 先重新检查当前角色和目标仍在 Registry、
  目标属于当前角色 allowed_recipients、剩余调用额度、下一层深度及活动栈，然后建立子帧。
- 子角色的 task 仅是本次 delegate.content，显式消息仅包含直接调用者发来的这项请求。
  不自动复制入口的当前用户消息、父角色全部消息、其他角色 Prompt 或全团队原始记录。
- 子角色遵循自己的 history/max_chars 策略。user_visible 可使用同一会话此前成功的用户/入口最终问答；
  none 不读取或添加旧历史。当前轮内部消息不变成用户可见历史。
- 子帧 reply 弹出该帧，将本次请求/回复作为 `DelegationResult` 返回直接父帧。
  父帧保持原任务，带着自己的累计咨询结果再次生成。孙角色正文只回到它的直接调用者，
  不自动出现在入口或兄弟角色的输入中；调用者可以在明确的新委托文本中选择转述内容。
- 入口帧 reply 才能完成整轮并返回用户。其他角色文本只作为协作结果或诊断 trace。
- 每次模型请求完全结束后才开始下一次，使用 while 循环管理显式栈，不建立并行委托队列，
  也不依赖 Python 递归深度。

当前帧的结果输入为严格冻结的模型：

```python
DelegationResult(*, sender: RoleId, recipient: RoleId, request: NonBlankText, content: NonBlankText)
# AgentCallInput 新增：delegation_results: tuple[DelegationResult, ...] = ()
```

该集合默认空且不进入旧调用的载荷；非空时进入 data.delegation_results。
每项必须发给当前角色并来自其允许咨询的角色，保留原问题以解释回复。
它们属于当前调用明确需要的数据，不受 history=none 排除，也不能像旧历史那样被静默裁剪。
结果使父角色上下文超限时，整轮明确失败，不把子角色正文当作替代最终答案。

## 额度、期限与循环

- 每轮只有一个可变调用计数器和一个绝对截止时间。入口、子角色、父角色恢复及重复咨询共用它们，
  不随压栈、返回或换角色重置。
- 额度在上下文预检之后、即将进入 `LLMClient.generate` 时扣减。计入成功或失败的客户端调用尝试，
  不代表供应商确认的计费请求；上下文预检失败、分派拒绝等未进入 generate 的情形不扣额度。
- Runner 的兼容扩展接口为
  `run(request, *, before_model_call: Callable[[], None] | None = None)`。
  Runtime 通过此同步钩子在实际调用前再次检查期限、注册状态和额度，然后扣减；钩子不传给模型。
  旧的单次 `run(request)` 仍可用，整轮累计计数属于 Runtime。
- 传给模型的 remaining_model_calls 包含本次调用。例如五次流程依次收到 5、4、3、2、1。
  入口为深度 0，子帧加 1，恢复父帧回到父深度。达到最大深度仍可 reply。
- 最后一次额度或深度上限处，模型仅被允许 reply；若仍返回结构合法的 delegate，Runtime 分别报告
  `model_call_budget_exceeded` 或 `delegation_depth_exceeded`。零余额恢复父帧时，在下一次模型请求前失败。
- 所有帧看到同一截止时间下的剩余秒数；等待历史、模型调用及结果返回都受该期限约束。
  上下文准备后也会再次检查，不在期限已过时发起新请求。
- 协作图可有循环，但**向当前活动栈中已有角色委托会失败**，包括自委托，分类为 `delegation_cycle`。
  已结束的子帧可以再次被咨询；反复咨询仍受到整轮共享额度限制。
  权限与余额/深度先检查，多个限制同时触发时报告首先触发的错误。

预算、权限、格式、子调用、上下文或网络失败均直接结束整轮，没有自动重试、超额“抢救”调用或子角色代答。
终态为 failed，reply=None；子角色调用错误保留原有安全分类。
用户取消入口时，会取消当前唯一活跃模型请求，关闭调用记录并清空临时栈，保存 cancelled 后传播 CancelledError。
下一轮使用新的栈、额度、期限及当前会话成功历史。不同会话可共享底层客户端而不共享这些状态。

## 调用与消息身份

模型动作格式仍只有原来的 reply/delegate 字段；sender、call_id、parent_call_id 等作为额外动作字段会失败。
正文中自称另一个发送者或包含伪造元数据 JSON，也不会改变实际路由。

框架为每个逻辑帧生成 frame_id，为每次模型请求尝试生成新的 call_id。
parent_call_id 指向创建该帧的那次 delegate 模型调用；previous_call_id 指向同一帧的上次模型调用。
因此父帧恢复后的新请求与旧请求共享 frame_id，但拥有不同 call_id，不能把恢复误认作一个新角色。

例如嵌套 A1 → B1 → C1 → B2 → A2：

| 调用 | parent_call_id | previous_call_id | 深度 |
| --- | --- | --- | --- |
| A1 | 空 | 空 | 0 |
| B1 | A1 | 空 | 1 |
| C1 | B1 | 空 | 2 |
| B2 | A1 | B1 | 1 |
| A2 | 空 | A1 | 0 |

这些 ID 保存在诊断记录，不从内容中解析。正常模型载荷仍使用角色 ID、任务、明确消息、目录、预算、
可见历史和本帧结果；框架不会把全团队诊断 trace 广播给模型。

## 可序列化诊断接口

`TurnResult` 新增 `model_calls: int = 0`，正常结果仍只包含状态、入口最终回复/安全错误和计数。
`Turn` 额外保存 `calls: tuple[AgentCall, ...]`、`messages: tuple[ConversationMessage, ...]`；
`Turn.result()` 排除原始用户消息及诊断 trace。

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
```

- AgentCall 是一次模型请求尝试，不是整个逻辑帧。完成意味着得到合法动作，不表示整轮成功或委托已经执行。
  预检失败的尝试可以留有 model_called=False 的失败记录，model_calls 只统计 True 项。
- 消息的 call_id 属于生成该消息的发送方模型调用；parent_call_id 与该调用一致。
  request 表示用户入口请求，delegate 表示通过分派检查的请求，reply 指向直接调用者。
  用户端点用 None 表达，不占用任意合法角色名（包括 user）。
- 元数据、时间和路由都由框架生成，正文只作为数据保留。严格冻结的类型检查帧身份、祖先引用、
  直接返回地址、消息/动作一致性及调用计数，拒绝身份或关系不一致的记录。
  持久化来源及完整性验证仍留给后续阶段。
- 最终失败不意味着诊断中不能保留已经完成的子角色动作；它们不会进入最终 reply 或成功用户历史。
  记录只有通用语义消息及安全元数据，没有活跃客户端、API Key 或额外私有推理字段。
- 本阶段在轮次终态将 trace 一次性保存到内存 Store。逐步持久化、恢复、遗留 running 识别及 SQLite
  仍是第 06 步，未暗中实现。SessionStore 方法签名保持不变。

所有新增类型及 `ModelCallBudgetExceeded`、`DelegationDepthExceeded`、`DelegationCycleError`
均从 `agent_harness.conversation` 导出，三个限额/循环异常继承原有 ActionPermissionError / AIProviderError。

## 验证边界

离线测试核对真实客户端接口调用次数、直接返回关系、各帧可见输入、并发会话隔离、期限和取消。
Gemini/DeepSeek 使用现有适配代码配合 MockTransport 跑完委托及父帧恢复。
没有在线请求，不把模拟传输视为真实模型协作质量或真实服务器 Schema 接受验证。
第 04 步临时“委托尚未实现”测试已替换为“子调用失败不得成为最终回复/成功历史且不超额救援”的更强边界测试，
而不是保留与新能力冲突的临时断言。
