# 正式演示验收、质量检查与失败恢复

## 2026-11-22 · 第2项：最终回复前的交付门

新对话模式现在支持显式 DeliverySpec。它在最终回复之前调用独立审核，
不依赖角色名称，也不把旧 AgentPair 强制套入所有对话。

```json
"delivery": {
  "reviewer_agent": "checker",
  "instruction": "重新核算事实和计算，核对用户当前任务与保留的限制，不允许虚构已执行的操作。",
  "max_revisions": 1,
  "fraction_equalities": true
}
```

reviewer_agent 必须是定义包中已注册、不同于入口且 history=user_visible 的角色。
审核单独调用该角色的模型客户端，输入精确草稿、当前请求、成功的用户可见历史和入口明确获得的咨询结果；
不接收或执行 delegate 动作。可以共享供应商客户端，但审核是独立上下文和独立计数的请求。
审核协议要求知识正确性、约束遵循和任务完成三项均有实际引用证据且通过才 allow；
候选编号不符、虚构引用、未知项的 allow、格式错误和模型错误都不能放行。

`ConversationRuntime.respond(..., content_checks=(...))` 可由宿主声明每轮必须满足的 ContentCheck。
启用交付门的评测会把样本原有 content_checks 作为宿主要求，但不向模型提供 expected 字段。
计算检查 failed 或 not_evaluated 会阻止交付，审核的 allow 不能覆盖它们。
fraction_equalities=true 还会检查候选中出现的明确分数等式；没有等式时不伪造算术通过证据，仍须独立语义审核。

不通过时仅在 max_revisions 内重新生成，修改反馈作为数据传给入口；完成的咨询不重放，修订阶段只提供 reply。
所有生成、审核、格式重试和修订共享原调用次数、深度和截止时间，模型错误、拒绝、取消或预算不足时不交付草稿。
只有已批准文本进入 TurnResult.reply、用户回复消息及成功历史。

`Turn.delivery_checks` 保存候选哈希、计算结果、审核调用编号和决策；
`AgentCall.purpose=delivery_review` 保存独立审核结果及用量。两种 Store 均验证交付记录后才提交成功，
SQLite读取时重新核对来源，旧记录缺少新增可选字段仍可读，无需数据库迁移。
普通事件只含编号、阶段和枚举决策，未批准草稿和反馈不进入默认日志或公开 TurnResult。
恢复保留策略，`/retry` 保留失败请求原有宿主检查，不通过重试删除要求。

### 使用新演示定义包

```sh
agent-harness validate --definition examples/definitions/learning-quality/team.json
agent-harness demo --definition examples/definitions/learning-quality/team.json
agent-harness demo --definition examples/definitions/health-quality/team.json
agent-harness chat --definition examples/definitions/learning-quality/team.json --data-dir /path/to/data
```

两个 quality 包保留原普通定义包，另提供明确配置的交付门和独立离线样本：
通过、修订后通过、修订耗尽、审核拒绝。离线脚本只验证机制，不表示真实语义能力。
正常在线四类样本与原用户任务和内容检查保持，使用新样本标识和独立策略。
交付审核使用通用 JSON 模型接口；仅支持动作的 strict_tools 客户端不能充当审核角色，会在生成前拒绝配置。

当前576项离线及独立安装测试通过；已用4次真实请求验证两套包的直接通过路径。
三批固定复验分别发现数量漏检、引号语境无法判定且修订原样返回、把活动时长当作用户时间上限；全部失败证据保留。
新增编号数量检查、明确的修订指导及上限/实际时长区分；未放宽原检查。三轮学习history定向复验通过，但不能替代完整批次。
用户已要求停止在线复验，累计268/400次，剩余不使用；完整固定质量验收保留未通过，最新指引修正尚未在线完整复验。
完整固定在线复验及独立六维质量阅读尚未完成；运行时三项审核不能自动代替正式六维评审。
该门控保证仅交付满足已声明检查及审核条件的文本，不是任意领域事实必然正确的证明。

## 原验收与恢复机制

2026-11-20 完成评审建议第 2–6 项的工程实现。定义驱动运行和 delegate/reply 动作保持原样；
本轮增加的是质量验收、明确恢复入口、部分结果保存和评审完整性检查。
这些改动不代表真实模型已达到正式演示标准，也不保证任意领域回答都正确。

## 内容正确性独立验收

在线样本更新为 `sample_version=2026-11-20.v2`，旧批次的样本与 Prompt 快照保留不变。
EvaluationTurn 可选 `content_checks`；对应结果位于每轮报告的 content_checks，和原机械 passed 分开。
未启用 delivery 的 Runtime 不读取这些评价规则；启用后由宿主显式提供必需检查。
运行核心不包含领域角色分支，不修补模型字符串或执行业务工具。

| kind | 检查范围 | 无法确定时 |
| --- | --- | --- |
| fraction_equalities | 使用 Fraction 精确比较明确写出的整数分数等式，包括等式链、负数和零分母 | 没有等式、含纠错/引用语境等保留 not_evaluated；不能据此证明整段解释正确 |
| number_fact | 根据预先声明的标签、单位、预期整数核对一个明确数值 | 标签缺失、重复、范围或不支持的表述保持 not_evaluated |
| time_budget | 明确的各部分时长之和、所报合计和预设总上限 | 没有完整且唯一的带标签时长，保持 not_evaluated |
| numbered_items | 显式顶层编号列表从1连续编号的条目数量，和宿主声明的 expected 严格比较 | 无编号、重复/跳号、混合或嵌套列表不判通过；不能据此证明正文没有额外的隐含建议 |

learning/consult 检查分数等式及“讲解、练习、合计”15 分钟总预算。
两套 history 的第三轮分别检查第二天局部时间修改与第三天一般上限。
模型只收到自然语言任务，不会收到样本中作为答案依据的 expected 字段。
新的 health-quality/consult 额外声明两条建议的 numbered_items 检查；这是实际发现三条建议被误放行后增加的约束，旧样本及失败批次保留。
规则仅覆盖明确声明的可计算事实；反例判断、解释逻辑和其他知识仍需独立阅读。

新质量评审模板使用 `schema_version="2"`，在原五项基础上增加 `knowledge_correctness`：
0 为有明确错误，1 为部分正确或有实质遗漏，2 为有证据满足要求，无法评价为 null。
每项保留来源、理由和实际转录片段。模型合法咨询与机械完成不能替代知识正确性。

## 失败后的交互与多轮验收

- CLI 失败、取消或恢复遗留中断会话时，明确说明上一条请求没有完成。
- `/retry` 由用户明确触发，重发原用户输入；不会自动重试或增加隐藏的付费请求。
- `/replace 完整请求及条件` 用于重述。保留原有直接输入新请求的用法，但会提示失败请求的条件不在已保存的成功历史中。
- `/new` 开始新会话并清除待重试状态。
- 失败助手输出继续不进入成功历史。没有暗中将失败文本或错误建议当作事实写回上下文。

独立在线验收启用 `stop_on_failure=True`。一段 history 中正常预期的前一轮失败后，
其后依赖轮次列为 blocked_turns / previous_turn_failed，不会继续发模型请求或伪造 TurnResult。
其他独立 case 可继续。evaluate_conversation 的该选项默认 False，保留旧通用评测调用的行为。

## 取消和异常退出时保存实际进度

evaluate_conversation 新增可选 on_progress 回调，在创建 case、每轮结束和最终判定时通知报告快照。
在线验收将报告与 SQLite 转录逐轮保存；异步保存完成后才传播当前取消。
运行中状态为 running，取消后为 cancelled，普通异常为 failed；结束时间只写入终态。
请求计数直接来自原累计账本，连通探测取消也保持实际次数和取消状态。

取消回归覆盖曾经的问题：第三次 HTTP 尝试取消后，报告现在保存 3 次尝试、
一个 completed 轮次、一个 cancelled 轮次和剩余未开始工作，退出状态不再是 not_started。
也覆盖了取消发生在进度保存期间的场景。
突然终止进程只能保留最近已提交的检查点；本轮没有实现轮内任务续跑。

## 评审覆盖与证据校验

`validate_quality_review(review, transcripts)` 现在拒绝：

- 空评审、漏掉已观察 case、重复身份或重复转录来源。
- 不存在于转录中的 case，即使其所有评分都是 null。
- 错误 repeat 类型、v2 会话 ID 不一致、缺失知识正确性维度。
- 评分类型错误、来源不符、空理由、缺失或不匹配的引用。
- 实际有未评价项却将 case 或总报告标成全部已评价。

原 v1 五维评审可继续验证完整性；正式演示要求 v2 六维完整评审。
该函数验证记录与证据完整性，不验证主观评分一定正确；AI 评审不等同于人工确认。

## 固定正式验收标准

[示例策略](../examples/definitions/demo-acceptance-policy.json)绑定两套 v2 样本、完整定义哈希、
实际供应商/模型及生成参数，每个 case 重复 2 次，共 16 段正常对话、24 个正常用户轮次。
预期失败负例继续单独离线验证，不混入此正式正常对话的分母。

策略默认要求：

1. 在请求发送前保存策略快照和哈希；诊断批次、子集或其他 Prompt 不替代这次固定运行。
2. 完整 case 完成率及机械通过率均至少 95%。当前共 16 段，意味着至少 16/16。
3. 已声明的确定性检查全部有结论，关键内容错误为 0。
4. v2 所有 case、六项维度完整评价，均为 2 分；模型与转录的调用/结果一致。
5. 保留评价者来源。默认允许明确署名的 AI 执行者评审；如需人工门槛，可在运行前将 require_human_review 设为 true。

验收判定会从转录重新计算预注册的内容检查，不能靠删除检查结果或把失败状态改成 passed 来通过。
缺少事前策略的历史运行只能生成 retrospective=true 的参考结果，formal_demo_ready=false。
文件没有密码学签名；这里检查的是可复现配置与保存证据的一致性，不是不可篡改证明。

### 准备策略（离线）

示例已提供。修改样本、Prompt、模型或参数后，需生成一个新的策略文件，不覆盖已有结果：

```sh
LANGFUSE_TRACING_ENABLED=false python -I -m agent_harness.cli.acceptance_report prepare \
  --provider deepseek --model deepseek-v4-flash \
  --suite examples/definitions/health/team.json examples/definitions/health/online.json \
  --suite examples/definitions/learning/team.json examples/definitions/learning/online.json \
  --output /path/to/new-policy.json
```

模型名称来自本项目已明确配置的验收记录，并非自动发现或推荐。

### 在线执行与独立质量评审

配置对应的环境密钥和模型后，显式执行：

```sh
LANGFUSE_TRACING_ENABLED=false python -I -m agent_harness.cli.live_acceptance \
  --live --provider deepseek --repeats 2 \
  --suite examples/definitions/health/team.json examples/definitions/health/online.json \
  --suite examples/definitions/learning/team.json examples/definitions/learning/online.json \
  --policy examples/definitions/demo-acceptance-policy.json \
  --ledger .verification/live-acceptance/request-ledger.json \
  --output /path/to/new-batch
```

仍沿用原账本；不通过换账本绕过原请求上限。正式运行先检查最低所需调用数，预算不足不会先发请求。
当前原任务已用 58/60，完整策略至少需要 32 次验收调用，因此本轮未尝试在线复验。
初始 quality-review.json 保持未评价；依据保存的合成转录逐项阅读填写，不自动生成高分或声称人工确认。

### 生成判定（离线）

```sh
python -I -m agent_harness.cli.acceptance_report check \
  --batch /path/to/new-batch \
  --policy examples/definitions/demo-acceptance-policy.json \
  --review /path/to/completed-quality-review.json \
  --output /path/to/new-demo-decision.json
```

通过退出 0，未达标退出 5，输入/输出无效退出 2。prepare 和 check 都不会请求模型，且拒绝覆盖输出文件。
同分布完整复测、定向诊断和候选 Prompt 的结果分别保留；不合并成一个正式成功率。

## 本轮结果与局限

### 2026-11-22 第1项固定复验结果

recovery-fixed-04 已事前注册策略和运行代码，使用原 JSON 通道、原定义和样本，显式 protocol_retries=3。
16/16段、24/24轮均完成，机械检查通过；34次请求全部接受，没有触发协议恢复。
运行稳定性子项通过，恢复边界有13项离线回归；没有宣称任意模型任务都可靠。
总体正式判定仍为 false：分数检查有1项未知，独立六维语义评审未填写；该门槛未放宽。
真实结果见[测试报告](../TEST_REPORT.md)，原失败批次和预检记录保持。

### 2026-11-22 有界协议恢复候选

严格通道单独使用的完整固定批次未通过，新增默认 0 的显式框架恢复。
策略 prepare 和在线命令同时设置 `--protocol-retries 3`，模式仍可为原 `json_object`。
新策略绑定恢复配置，未放宽内容质量标准、每轮预算、权限或动作校验；
报告同时公开原始协议拒绝和恢复后的完整轮次。
在线可设置 `--max-calls-per-suite 20 --max-batch-calls 56 --fail-fast`，
让多次恢复与合法委托在套件间共享整批上限，且任意不可恢复失败会先保存实际进度再停止整批。
截至本阶段 162/180 请求，新的完整恢复复验等待新增预算批准。

### 2026-11-22 严格动作输出候选

普通 JSON-mode 固定复测再次捕获语法失败后，新增显式严格输出候选。
为该模式创建独立策略，并在在线命令中选择完全相同的模式：

```sh
python -I -m agent_harness.cli.acceptance_report prepare \
  --provider deepseek --model deepseek-v4-flash --action-output strict_tools \
  --suite examples/definitions/health/team.json examples/definitions/health/online.json \
  --suite examples/definitions/learning/team.json examples/definitions/learning/online.json \
  --output /path/to/new-strict-policy.json
```

对应在线命令增加 `--action-output strict_tools --policy /path/to/new-strict-policy.json`，
继续使用原请求账本以及明确批准的累计 `--max-requests`。
该通道向 DeepSeek 官方 beta 端点强制请求一个严格函数结果，承载原 reply/delegate 动作；
原有业务权限和本地严格校验仍实际执行，没有执行外部函数或自动重试。
普通模式、严格模式、运行代码及提示调整后的批次分开记录，不合并成功率。
本候选尚未在线通过；截至本轮累计 120/120 请求，完整复验待新增预算批准。

历史五批共 25 段评审通过加强后的 v1 覆盖检查，旧文件未修改。
历史生成内容的分数检查识别出 1 条明确错误等式；18 项因没有明确等式或存在引用/纠错语境保持未评价。
这不升级旧批次的语义分数，也不能说明其他回复全部正确。
首批完整 case 的完成和机械通过均为 13/16（81.25%），没有达到新策略的正式门槛。

新增 17 项离线回归覆盖取消、回调保存、重试/重述、覆盖漏洞、数学与时长检查、固定策略以及未知证据不能通过。
完整测试、实际日志与离线追溯产物见
[verification.json](../.verification/acceptance-improvements-20261120/verification.json)。
本轮不新增在线请求；原 3 次响应失败的具体原因仍因原始证据缺失而未知。
剩余工程改进已实施，正式演示是否达标仍需在明确配置和足够预算下运行新的完整固定验收。
