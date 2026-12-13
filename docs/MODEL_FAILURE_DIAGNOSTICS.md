# 模型响应失败定位

## 2026-11-22 · 第 1 项本轮验收结果

运行稳定性固定复验已通过：recovery-fixed-04 使用原 JSON 通道和独立注册的 protocol_retries=3 策略，
**16/16段、24/24轮完成，34次真实调用，本批0次模型/格式拒绝**。所有调用、转录、来源哈希和预算一致，
原每轮8次/30秒/深度限制保留。累计196/220，剩余24次不继续消耗。

使用交互 CLI 时显式设置 `AGENT_HARNESS_PROTOCOL_RETRIES=3`，或程序中传入
`ConversationRuntime(services, protocol_retries=3)`。默认0及旧接口行为保持。
严格通道单独使用的失败候选不作为该结果的依赖，也没有将其失败结果合并为成功率。

本批没有触发恢复，恢复边界由13项离线测试验证；完整离线回归546项通过。
当前结果只对应这次预注册固定运行；整体语义质量门槛仍未通过，历史缺失的三次响应不能追溯还原。
具体证据见[运行判定](../.verification/runtime-stability-20261122/recovery-fixed-04/runtime-stability-decision.json)、
[测试报告](../TEST_REPORT.md)和本文件保留的各阶段实际记录。

## 2026-11-22 · 有界协议恢复

严格通道单次检查通过，但其完整固定批次 `strict-fixed-03` 仍失败：41 次请求，19/24 计划轮次完成，
捕获额外字段、重复键等 4 次协议拒绝，依赖轮次保持阻断。供应商的 strict 标志不能替代本地校验或恢复。
当前累计 **162/180**，尚有 18 次；新的完整固定复验最低 32 次，不能在现有余额内启动。

针对已实际重现的协议失败，新增**默认关闭、显式启用**的框架恢复：

```python
ConversationRuntime(services, protocol_retries=3)  # 每个尚未完成动作最多额外 3 次
```

- 只处理已拒绝的 `content_json` / `action_schema` 输出；该输出没有执行任何动作。
- 权限拒绝、HTTP、网络、超时、外层响应或存储错误不重试。不修补字符串、不删除字段后接受。
- 每次尝试都有独立 call_id，失败记录保留，previous_call_id 连接同一帧；token 和真实请求逐次计数。
- 所有尝试共享原每轮模型调用上限和截止时间，配置上限不会重置这些预算。
- 已完成的协作者结果仍在父帧中，不重放已完成委托；恢复模式会为活动父帧收尾预留调用，
  余额不足以完成新委托及返回时仅提供 reply。
- 重试提示只含固定错误类别，不回填模型失败正文。失败和取消不会成为用户最终回复或成功历史。

`evaluate_conversation(..., protocol_retries=0)` 同步支持该显式选项。
CLI chat/run/evaluate --live 使用 `AGENT_HARNESS_PROTOCOL_RETRIES=0..3`；
独立策略和在线验收使用 `--protocol-retries 3`，配置纳入新策略哈希。
在线报告 `protocol_recovery` 分别列出 rejected_attempts、recovered_turns、unrecovered_turns，
不会把最终完成轮次包装成供应商从未失败。
`--fail-fast` 在不可恢复的失败轮次保存后停止整批；`--max-batch-calls` 给所有套件和重复共享的额外调用上限。

有界恢复的 13 项离线边界测试通过，完整回归 **546 项通过**。
新固定策略复用原 JSON 通道、模型及定义，显式启用 protocol_retries=3；严格通道候选不作为已通过的依赖。
新策略见 [recovery-policy.json](../.verification/runtime-stability-20261122/recovery-policy.json)。
尚未在线运行该恢复策略，等待用户批准新增累计额度；旧批次结果不改写、不合并为稳定性通过。

## 2026-11-22 · 在线重现与严格动作输出修复

用户明确批准将原累计上限从 60 提高到 120 后，保留同一账本完成两批固定复测，新增 62 次请求。
第一批 30 次：22/24 轮已尝试，21 轮完成；learning/history 的回复包含额外 `recipient:null`，
违反既有 reply 契约，后续两轮按策略阻断。第二批在明确互斥字段后使用剩余 32 次：22/24 轮已尝试，
19 轮完成；实际捕获三次 `content_json/invalid_json`，其中两次为未转义换行，一次为 JSON 后追加正文。
第二批还出现额外合法咨询，累计额度耗尽后剩余工作未启动。这两批均不通过，不混合成成功率。

这是本轮重现问题的实际根因证据；2026-11-19 三次原始失败响应依然缺失，不能据此宣称历史根因已还原。
生成文本、JSON 偏移、call_id、账本和结果见
[本轮在线批次](../.verification/runtime-stability-20261122/verification.json)。

针对普通 JSON mode 仍返回不合法 JSON 的实际证据，新增显式选择的 DeepSeek 严格动作通道：

```python
async with open_provider(settings, action_output="strict_tools") as client:
    services = RuntimeServices({"default": client})
    # 使用原有 Factory / ConversationRuntime；动作继续只有 reply / delegate。
```

该通道使用 [DeepSeek 官方 strict 工具输出协议](https://api-docs.deepseek.com/guides/tool_calls/)，
向官方 `https://api.deepseek.com/beta/chat/completions` 强制请求一次 `emit_action` 函数结果。
这个函数仅承载原有动作值，不执行外部工具。远端 Schema 从同一个 `action_schema` 投影，
本地仍执行完整动作及接收方权限校验。非法 JSON、额外正文、多函数、错误函数、字段不符均继续拒绝，
没有自动重试、字符串修补或降级。普通模式与旧 AgentPair / ReAct 保持默认行为。

交互 CLI 可显式配置 `AGENT_HARNESS_DEEPSEEK_ACTION_OUTPUT=strict_tools`；在线验收和策略准备命令使用
`--action-output strict_tools`。模式、端点和生成参数进入新策略配置哈希，旧 JSON-mode 策略不能直接复用。
响应取证记录 `action_output=strict_tools`、`content_encoding=function_arguments` 和实际 adapter_failure。

新增严格通道回归 9 项通过，完整离线回归 **533 项通过**。当前原账本为 **120/120**，
严格通道尚未在线验证；已准备 [strict-policy.json](../.verification/runtime-stability-20261122/strict-policy.json)
和 [strict-plan.json](../.verification/runtime-stability-20261122/strict-plan.json)，等待用户批准新增累计额度。

## 2026-11-22 · 稳定性复测准备

已离线复现并修复一处**验收取证故障**：响应中的不成对 Unicode 代理字符曾经使
`response_diagnostic` 返回不可写入 UTF-8 的字符串，随后 `write_json` 抛出 `UnicodeEncodeError`，
供应商响应的原始拒绝阶段未能完整保存。这不是首批三次历史失败根因的还原。

DeepSeek 的非流式完成响应校验提取为无 I/O、无用量记录的内部 `_completion_text`，
真实生成和验收取证共用同一组严格规则。取证先执行同一个严格外层 JSON 检查，
只在响应通过该检查后提取生成文本；诊断新增 `protocol.adapter_failure`，
外层解析拒绝另保留 `protocol.response_failure`。异常 Unicode、重复外层键、非有限数、
无效字段、结束状态和生成 JSON 的实际分类均能保存，诊断检查不会重复累计 token。
原有 `content_json_valid` 仍是历史兼容的语法观察字段；应以 `adapter_failure` 和实际调用结果判断是否接受。
动作 Schema 和权限错误仍由后续 `parse_action` 判定。

新增 7 项离线测试通过，完整回归 **523 项通过**。合成端到端用例验证同一故障在响应产物、
账本和报告中保持一致，以及单次失败不会自动重试。旧测试与定义 Schema 保留。
预检确认当前固定策略匹配两套 v2 样本、原定义及原 DeepSeek 模型/生成参数，完整运行最低 32 次调用。
原账本仍为 **58/60**，尚未执行本轮在线请求；凭据已由用户指定的本机文件提供，内容不写入产物。
详细预检与下一次完整运行参数见
[verification.json](../.verification/runtime-stability-20261122/verification.json)。

累计额度只有经用户明确批准后才能提高。新增离线命令
`python -I -m agent_harness.cli.acceptance_budget --ledger PATH --new-maximum N --authorization APPROVAL_REFERENCE`
在原账本中追加批准引用、时间、原/新上限和已用次数；不删除请求、不重置 probe。
`RequestLedger` 和在线 CLI 仍默认 60，普通重新打开或传入更高 `--max-requests` 不会自动提高旧账本上限。
本轮尚未运行额度扩展命令，也不将离线通过记录成在线稳定性验收完成。

## 2026-11-20 · 原始诊断补充

2026-11-20：针对在线首批 3 次 HTTP 200 / `model_error` 补充诊断。
DeepSeek 非流式 `generate` 的拒绝原因现在可由模型客户端、会话记录、事件、评测报告与验收请求账本关联查看。
没有增加自动重试、格式修复、模型回退或新动作。

## 历史排查结果

首批请求 7、22、29 的账本与失败调用 ID 对应，HTTP 均为 200。
各调用独立记录的 output_tokens 分别为 281、248、585；错误码均为 `model_error`。
按当时的代码路径，usage 在外层响应 JSON 成功解析后记录，而动作 Schema 错误会报告为 `invalid_action`。
因此证据将失败范围缩小到供应商返回的完成状态、字段/内容检查或生成文本的 JSON 检查。
这是一项基于代码与保存数据的推断，不是对具体拒绝原因的还原；不能仅凭 token 数量判断是否截断。

首批未保存响应正文、finish_reason 或实际解析错误，具体原因仍未知。
本轮核对原 70 个验收制品的 SHA-256，均与历史清单一致；其后保存的 25 份生成内容通过离线 JSON 与动作解析。
这些是后续成功内容的检查，不能重现或代替首批丢失的失败响应。
详细证据见 [historical-audit.json](../.verification/model-failure-diagnostics-20261120/historical-audit.json)。

本轮新增在线请求为 0；当前执行环境未配置 DeepSeek 密钥与模型。
原任务账本保持 58/60，不改写旧批次、不重置额度，也不将离线注入测试计为在线验证。

## 诊断契约

`agent_harness.diagnostics.ModelFailure` 是严格、冻结、只含白名单类别与数字的模型。
`AIProviderError` 和 `AIUnavailable` 兼容原有位置参数，新增可选关键字 `failure`。
可用 `exception_failure(error)` 取得经校验的诊断；任意注入异常文本、字典或不合法元数据不会成为诊断。

| stage | 含义与典型 reason |
| --- | --- |
| transport | `timeout`、`network_error` |
| http | `http_status`；附 HTTP 状态数字 |
| response_json | 外层响应不是有效 JSON 对象，包括 `invalid_json`、`not_object`、`invalid_unicode` |
| response_shape | `provider_error`、`missing_field`、`invalid_field_type`、`empty_choices`；field 标出固定字段位置 |
| completion | `unexpected_finish_reason`、`unexpected_tool_calls` |
| content | `invalid_field_type`、`empty_content`、`content_too_large` |
| content_json | 生成文本的 `invalid_json`、`duplicate_json_key`、`non_finite_json`、`not_object`、`invalid_unicode`、`excessive_nesting` |
| action_schema | `invalid_action`：JSON 有效，但不是合法的 reply/delegate 动作 |
| action_permission | `forbidden_recipient`：动作目标未获允许 |
| client | `unexpected_client_error`：注入客户端发生未分类异常，原异常文本不外泄 |

可选字段为 provider、field、http_status、finish_reason、content_chars、json_error_offset。
finish_reason 只接受已知枚举，未知字符串或其他类型归为 `other`，不记录其原文。
field 只接受代码规定的字段路径，不包含模型自行返回的键名。
JSON 偏移只记录数字；不记录解析器错误原文、正文、请求头或凭据。

例如：

```json
{
  "stage": "content_json",
  "reason": "invalid_json",
  "provider": "deepseek",
  "http_status": 200,
  "content_chars": 32,
  "json_error_offset": 15
}
```

原有 `model_error`、`model_unavailable`、`invalid_action`、`forbidden_recipient` 等错误码与安全消息继续使用。
`failure` 是补充定位信息，正常 `TurnResult` 的用户错误消息不包含正文。
无诊断的既有记录读取为 `failure=None`，不得推测填入具体原因。
AgentCall、ConversationEvent 与评测 CallReport 新增可选 failure 字段；定义 Schema 未变化，SQLite 无需新增表。
新记录包含扩展字段，读取它们应使用本轮运行代码；未承诺旧发行物可读取新增诊断。

DeepSeek 非流式路径提供完整供应商响应分类；共用 HTTP 与最终 JSON 检查也用于原 DeepSeek 流式路径，
但本轮没有宣称覆盖所有流式协议失败，亦未改造 Gemini 的供应商内部解析。
通用对话动作 JSON、Schema 与权限诊断适用于各供应商和显式注入的客户端。

## 如何关联记录

1. 会话的 `AgentCall.failure` 与其 `call_id` 一起保存，可经 runs show / session export 查看。
2. agent_failed / turn_failed 事件附带同一诊断，保留 session_id、turn_id、call_id；事件仍默认只有元数据。
3. 评测报告在 `calls[].failure` 保存诊断；验收汇总的 failures 列表增加 call_id 和 failure。
4. 独立在线验收的 LedgerTransport 用 call_id 将 HTTP 请求与模型处理结果关联，新增
   `model_outcome=accepted/rejected/cancelled`、error_code、failure。
   HTTP 200 不再被误解为模型结果已获接受；accepted 仅表示本次模型动作被接受，不表示整轮或语义质量通过。
5. 连通探测的失败也保留可取得的 failure。原有显式合成响应产物继续独立保存，普通事件不新增正文。

查看失败时先比较 stage/reason，再用 call_id 对照请求账本、逐调用结果和独立响应产物。
比如 content_json/invalid_json 与 action_schema/invalid_action 的修复方向不同，不能一律重试或放宽校验。

## 验证

新增测试仅使用合成数据及 MockTransport，覆盖 HTTP 200 的拒绝分类、未知结束状态脱敏、
重复键/非有限数/非法 Unicode、网络与状态错误、动作校验分层、SQLite 保存重开和旧记录兼容、
事件/评测/账本的实际 ID 关联、凭据不进入诊断及请求失败不自动重试。
实际检查结果与日志见本轮 [.verification](../.verification/model-failure-diagnostics-20261120/verification.json)。

历史根因仍未知；待获得同类失败的完整诊断后，再针对证据增加回归用例和必要修复。
