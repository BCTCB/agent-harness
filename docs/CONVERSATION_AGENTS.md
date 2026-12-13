# 第 03 步：Factory、注册表与单次 Agent 调用

`agent_harness.conversation` 提供从已编译定义创建统一 `AgentRunner` 的入口。
角色 ID、Prompt、档案名和协作边均来自定义；没有领域子类，也不强制执行旧 AgentPair 审核流程。
2026-11-22：显式 TeamSpec.delivery 可选定独立审核角色；AgentRunner.review 使用独立结构化审核协议，
与普通 run 的 reply/delegate动作分开。未配置 delivery 的 reviewer/checker仍只是普通协作者。
每次 `run()` 最多请求模型一次，返回 `reply` 或 `delegate` 动作。
第 04 步已提供[上下文和多轮历史](CONVERSATION_RUNTIME.md)，第 05 步已提供
[串行委托调度](DELEGATION.md)。Runner 本身仍不递归调度。

## 离线使用

以下内容放在异步函数中即可调用，不需要密钥或网络。`team.json` 使用前两步的定义契约。

```python
from agent_harness.conversation import (
    AgentCallInput, AgentFactory, CallBudget, RuntimeServices, load_definition,
)

class OfflineModel:
    supports_streaming = False

    async def generate(self, instruction, data, *, schema=None):
        return '{"action":"reply","content":"这是明确使用离线模型的结果。"}'

services = RuntimeServices({"default": OfflineModel()})
team = load_definition("/path/to/definitions/team.json", model_profiles=services.profile_names)
factory = AgentFactory()
registry = await factory.create_registry(team, services)
async with registry:
    action = await registry.get(team.entry_agent).run(AgentCallInput(
        task="当前用户问题",
        budget=CallBudget(remaining_model_calls=8, remaining_seconds=120, depth=0, max_depth=3),
    ))
    print(action.model_dump())
```

Factory 创建和 Registry 注册本身不会调用模型，也不自动切换到模拟模型。
预算由可信宿主传入：`remaining_model_calls` 包含本次调用，必须是正整数；
`remaining_seconds` 是有限正数；深度是非负整数且不能超过 `max_depth`。
Runner 会限制单次模型调用的时间，并在深度已到上限或仅剩本次调用额度时只允许 `reply`。
全局共享计数、整轮状态和递归调度仍由后续 Runtime 负责；本接口不会自动递减宿主的预算对象。

## 复用实际供应商

可以直接把已有 `LLMClient`（含 GeminiClient / DeepSeekClient）作为共享客户端传入
`RuntimeServices({"档案名": client})`。关闭 Registry 或 Runner 不会关闭该共享客户端。

若需要 Factory 为每个实例创建并管理独立资源，使用返回**新异步上下文管理器**的工厂：

```python
from agent_harness.providers.gemini import GeminiSettings
from agent_harness.conversation import RuntimeServices, open_provider

services = RuntimeServices(owned_profiles={
    "default": lambda: open_provider(GeminiSettings.from_environment()),
})
```

`open_provider()` 复用现有 `create_provider` 和供应商适配，拥有一个 `httpx.AsyncClient`。
可传 `GeminiSettings` / `DeepSeekSettings`；省略设置时使用已有环境选择方式。
创建时不发模型请求，实际调用时沿用供应商配置检查及错误类型。API Key 仅保存在运行服务中，
不写入 Spec、快照、动作或新诊断信息。

同一名称不能同时声明为共享档案和自有档案。服务构造时复制名称映射，之后改变原映射不会改变绑定。
自有工厂每次调用须产生独立资源租约；外部共享客户端应使用共享档案入口。
自定义上下文管理器若在进入阶段失败，须通过自身 `try/finally` 或 `async with` 释放已经取得的资源。
`open_provider()` 已这样处理 HTTP 客户端，供应商构造失败也会关闭它。

## 接口与生命周期

主要类型均可从 `agent_harness.conversation` 导入：

```python
RuntimeServices(
    model_profiles: Mapping[str, LLMClient] | None = None, *,
    owned_profiles: Mapping[str, Callable[[], AsyncContextManager[LLMClient]]] | None = None,
)
RuntimeServices.profile_names -> frozenset[str]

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

await AgentRunner.run(request: AgentCallInput, *, before_model_call: Callable[[], None] | None = None) -> ReplyAction | DelegateAction
await AgentRunner.aclose() -> None
```

- 角色 `agent_id` 等于 Spec 的 `id`；每次创建生成新的 UUID `instance_id`，ID 生成器可注入。
  `spec`、`agent_id`、`instance_id`、`session_id` 为只读属性。
- Registry 默认生成独立会话 UUID，也允许宿主传入非空会话 ID。每个 Registry 拥有独立注册表，
  公开 `.agents` 为元组，`.closed` 表示已进入关闭状态；没有进程级角色表。
- `create_registry()` 先检查团队角色、入口、协作引用及服务档案是否完整，再逐个创建和注册。
  任一步失败，当前及此前创建的自有资源均清理，不返回部分初始化的 Registry。
- 单独 `create()` 返回尚未注册的 Runner，调用前须 `registry.register(runner)`。
  同一 Runner 不能注册到第二个 Registry，重复角色或实例 ID 不会替换已有注册。
  手动注册失败后，候选 Runner 的清理由调用者负责；批量入口已经处理该清理。
- Registry 支持 `async with`。关闭后拒绝查找、注册及新调用；关闭时先取消活跃调用，再释放自有资源。
  重复或并发关闭只执行一次资源释放。某个资源关闭失败，仍会尝试其余 Agent 的清理。
  若等待关闭的调用者被取消，清理任务继续执行，可再次 `await aclose()` 等待结果。
- Factory 和 Runner 不保存对话内容或当前请求的共享可变容器。每次请求使用新的局部载荷及 Schema；
  共享模型服务不等于共享上下文。一个 Runner 可接收并发单次调用；同一会话的轮次并发策略留给第 04 步。

## 单次输入与系统指令

输入模型均为严格、冻结的 Pydantic 类型，禁止未知字段：

```python
AgentCallInput(*, task: NonBlankText, budget: CallBudget,
               messages: tuple[CollaborationMessage, ...] = (), history: tuple[HistoryTurn, ...] = (),
               delegation_results: tuple[DelegationResult, ...] = ())
HistoryTurn(*, user: NonBlankText, assistant: NonBlankText)
DelegationResult(*, sender: RoleId, recipient: RoleId, request: NonBlankText, content: NonBlankText)
CallBudget(*, remaining_model_calls: int, remaining_seconds: float, depth: int, max_depth: int)
CollaborationMessage(*, sender: RoleId, recipient: RoleId, content: NonBlankText)
RecipientInfo(*, id: RoleId, description: NonBlankText)
```

系统指令严格由 `resolved_spec.prompt + "\n\n" + ACTION_PROTOCOL` 组成，原 Prompt 逐字符保留。
`ACTION_PROTOCOL` 位于 `conversation.messages`，只描述两类动作、身份、权限和可信数据边界。

传给 `LLMClient.generate(instruction, data, schema=...)` 的 `data` 包含：

| 字段 | 来源 |
| --- | --- |
| `agent_id` | 已注册 Runner 的角色 ID |
| `task` | 当前调用的明确任务 |
| `messages` | 宿主明确传入的协作消息；每条必须发给当前 Agent |
| `recipients` | Registry 中已存在、位于当前 Spec 允许边内的角色 ID 和说明；预算不允许继续委托时为空 |
| `budget` | 本次调用的剩余额度、期限和深度 |
| `history`（可省略） | 第 04 步按角色策略及字符预算保留的成功完整问答对 |
| `delegation_results`（可省略） | 第 05 步返回当前调用帧的直接子角色问答，不包含兄弟或孙角色原始记录 |

模型不能通过输出创建角色、修改目录或冒充发送者；这些字段不属于合法动作。
第 04 步 ContextBuilder 已在每次 Runner 调用前执行 `context.history` 选择和 `max_chars` 预检，
规则与计数范围见[运行说明](CONVERSATION_RUNTIME.md)。省略 history 的旧调用仍使用同一载荷形状。
消息正文保持在数据载荷中，不提升为系统指令。调用失败不重试，取消向上传播，不产生伪造回复。

## 动作与 Schema

```json
{"action":"reply","content":"回复内容"}
```

```json
{"action":"delegate","recipient":"some_id","content":"协作请求"}
```

`action` 必填，`content` 必须是含非空白字符的严格字符串。`delegate.recipient` 必填且符合 RoleId 规则。
`reply` 不接受任何 `recipient` 字段，包括 `null`；两种动作都禁止额外字段。

```python
action_schema(allowed_recipients: Iterable[str] | None = None) -> dict
parse_action(raw: str, *, allowed_recipients: Iterable[str] | None = None) -> AgentAction
```

`action_schema()` 从 `ReplyAction | DelegateAction` 的 TypeAdapter 生成，按本次可用目录限制接收方枚举。
目录为空时只导出 ReplyAction Schema。每次返回独立字典；不另维护一套动作字段表。
`parse_action()` 严格拒绝坏 JSON、重复字段、非有限/溢出数字、非法 Unicode、未知动作、缺失字段、
额外字段、Markdown 包裹和尾随文本。解析后还校验接收方，模型或客户端修改 Schema/载荷不能扩大权限。

`None` 表示通用协议工具只做结构校验；Runner 始终传实际目录，即使目录为空。
Runner 返回的 `delegate` 仅是动作，不会自行联系被委托者。第 05 步 Runtime 会在分发前再次检查
注册状态、允许边、调用栈、深度和共享预算。`before_model_call` 是可信 Runtime 的同步扣费/检查钩子，
在上下文预检完成后、即将进入 `LLMClient.generate` 时调用一次，不传给模型。
直接调用 Runner 不负责跨多次调用累计预算；整轮共享计数由 Runtime 维护。

## 错误与当前验证范围

- `ActionValidationError`、`ActionPermissionError` 继承现有 `AIProviderError`，说明固定，不包含模型原文。
- `AgentCallTimedOut` 继承现有 `AIUnavailable`，超时会取消单次模型请求。
  供应商的 `AINotConfigured` / `AIUnavailable` / `AIProviderError` 原样传播；未知客户端异常转成通用 `AIProviderError`。
- `AgentInitializationError` / `AgentLifecycleError` 为固定说明的 RuntimeError，不回显资源异常或凭据。
- `AgentRegistryError.code` 区分 `not_registered`、`already_registered`、`duplicate_agent_id`、
  `duplicate_instance_id`、`agent_not_found`、`agent_closed`、`registry_closed`、`registration_mismatch`。
- 调用输入的类型错误由 Pydantic `ValidationError` 报告；明确发给其他角色的输入消息在模型调用前拒绝。

离线测试覆盖类型/Schema/解析一致性、并发隔离、权限、初始化失败/取消回滚、幂等关闭、清理失败继续、
调用超时/取消，以及两种现有供应商在 MockTransport 上的真实请求编码与动作解析。
未执行在线模型评测，不将离线传输测试表述为真实服务器对 Schema 的接受或模型行为质量验证。
