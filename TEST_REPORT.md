# Agent Harness 最终测试与交付报告

## 2026-12-13 · 代码目录分组

本次只移动代码文件、修正导入和文档引用，未拆分或改写运行逻辑。40个模块按职责归组，
包顶层Python文件从22个减至2个，conversation顶层从23个减至4个。当前目录见[README](README.md#code-layout)。

- 根包及conversation的公开导出名称保持；CLI和原Schema导出命令保持可用。内部模块的直接导入路径随新目录更新。
- 原实现除import外的语法树保持一致；四套示例定义哈希、公开/包内Schema均保持。
- 改动前576项通过；整理后576项通过（13.328秒），源码目录外独立安装后576项也通过。
- Python3.10语法检查通过；独立安装使用Python3.13，未将语法检查宣称为3.10实际运行。
- 未发起付费在线模型请求；此前内容质量未通过、用户停止复验的结论保持。

验证和逐文件迁移清单位于[目录整理记录](.verification/directory-reorganization-20261213/result.json)。下方为历史阶段记录，当前代码位置以README为准。

## 2026-11-22 · 第2项：工程已实现，在线质量未通过并按用户要求停止

当前完整回归 **576项通过（8.303秒）**，较原546项增加30项，旧断言未放宽。
新发行包在源码目录外独立安装后，576项测试亦全部通过；Python3.10语法、公开/包内Schema及diff检查通过。
已实现交付门、独立审核、计算检查、有限修订及来源验证；**完整固定质量验收尚未通过**。

- `delivery-fixed-01` 用22次调用后主动停止：用户要求两条建议，入口给三条，审核误放行。保留真实证据，新增宿主声明的编号条目数量检查和数量约束。
- `delivery-fixed-02` 用24次调用，8轮完成后遇到无法判定的分数语境；一次修订原样返回，交付门正确阻断，无用户最终回复，按失败即停结束。
- 未放宽引号/纠错语境检查；已补充按检查类型的明确修订指引，等式与说明分行，不向模型提供expected答案。
- `delivery-diagnostic-02` 用8次调用，学习history三轮全部完成、独立审核均通过、无协议拒绝。此为定向检查，不能替代完整固定复验。
- `delivery-fixed-03` 用14次调用，4轮完成后因把9分钟活动时长当作第三天上限而失败；原上限应是10分钟。两份草稿均被拦下，无最终回复。
- 已补强上限与实际时长的修订指引及对应回归；该最新修正只有离线验证，未进行新的完整在线复验。
- 用户明确要求“停止在线复验，保留当前未通过结论”。原账本最终 **268/400**，本项新增72次；剩余132次不再使用。没有启动额外两批，也没有在停止指令后调用供应商。

[最后一批正式判定](.verification/delivery-quality-20261122/delivery-fixed-03/formal-quality-decision.json)为 **formal_demo_ready=false**：
交付记录来源检查通过，但运行未完成、覆盖不足、六维独立评审不完整。没有把运行时三项审核自动复制成正式六维高分。
本项工程实现不等于完整质量验收通过，不能标记第2项端到端完成。最新策略v4只作为离线已验证的候选保留。
原普通定义包及哈希不变；显式启用的新包见 [health-quality](examples/definitions/health-quality/team.json)、[learning-quality](examples/definitions/learning-quality/team.json)。

完整产物位于 [.verification/delivery-quality-20261122](.verification/delivery-quality-20261122)。下方准备记录与旧批次均作为历史保留。

## 2026-11-22 · 第2项：交付前内容门控与固定复验准备

**交付门、有限修订和审核来源检查已实现；完整在线质量复验尚未执行，不标记第2项完成。**

- 改动前完整基线546项通过。新增23项交付边界/集成测试，完整回归**569项通过（9.371秒）**。
- TeamSpec新增可选delivery，普通包和旧定义哈希保留；两个新quality包显式启用独立审核。
- 计算检查failed/unknown不能交付，审核必须绑定精确候选，三项判断全通过且引用真实片段才允许。
- 修订有界，生成/审核/格式恢复共享原8次/30秒及整批额度，已完成咨询不重放。
- 未批准草稿不进入公开回复和成功历史；两种存储提交和SQLite恢复均验证审核来源，/retry保留宿主检查。
- 两套离线包均通过四种路径：通过、修订后通过、耗尽、审核拒绝。普通旧示例及测试保留。
- 已用原220次额度内**4次真实调用**验证两套包各1个正常case，2个候选全部独立审核通过。
  此为直接通过路径的定向检查，未用它替代完整固定验收。
- 原账本当前**200/220**，剩20；新增审核计入预检，完整两套各两次最低56次。
  已准备新quality-policy；待批准方案为累计400，从当前最多200次，最多两批固定各96次、其余定向检查最多8次。
- 尚未执行完整新质量批次或独立六维实际内容阅读；不会将运行时审核结果直接复制成独立评审高分。

代码、日志、真实检查及新策略位于 [.verification/delivery-quality-20261122](.verification/delivery-quality-20261122)。

## 2026-11-22 · 第 1 项运行稳定性固定复验通过

**第 1 项工程修复与本轮运行稳定性验收已完成；整体内容/语义质量验收仍独立保留。**

最终批次 [recovery-fixed-04](.verification/runtime-stability-20261122/recovery-fixed-04/results.json)
在发送前注册新策略与完整运行源码哈希，使用原定义、原两套 v2 样本、原 DeepSeek 模型和生成参数，
显式配置 protocol_retries=3；保留原每轮 8 次/30 秒/深度上限，整批最多 56 次，失败即停。

| 检查 | 实际结果 |
| --- | --- |
| 完整对话 / 用户轮次 | **16/16 段、24/24 轮完成**，机械检查均通过，无跳过或未启动 |
| 真实 HTTP / 模型调用 | **34 次**，全部 HTTP 200、动作获接受，调用记录与账本一一对应 |
| 本批模型/格式错误 | **0**；rejected_attempts=0 / recovered_turns=0 / unrecovered_turns=0 |
| 合法委托 | 5 条，全部合法 |
| 轮次耗时 | p50=2.366 秒，p95=10.840 秒，最大11.633秒；均在原30秒限制内 |
| 供应商实际用量 | input=36,855，output=11,362，total=48,217 tokens；34 次均已知 |
| 请求模型 / 实际返回标识 | deepseek-v4-flash / deepseek-flash |
| 最终离线回归 | **546 项通过，7.658 秒**；本任务新增30项，旧测试保留 |
| 原账本累计 | **196/220**，本任务实际新增138次；剩24次不继续使用 |
| 证据核对 | 策略、源码、转录、调用 ID/用量、预算、原账本前58条和旧69个非账本制品核对通过 |

[运行稳定性判定](.verification/runtime-stability-20261122/recovery-fixed-04/runtime-stability-decision.json)通过。
本批没有实际触发协议恢复，恢复行为的计数、取消、期限、权限、持久化和不重放子调用由13项离线测试验证；
不把当前有限固定样本当作任意任务的可靠性估计。

[整体正式质量判定](.verification/runtime-stability-20261122/recovery-fixed-04/formal-quality-decision.json)
继续为 formal_demo_ready=false：1项分数检查因引用/纠错语境保持未评价，六维独立语义评审未填写。
没有改写质量标准、自动补高分或将运行通过宣称为第2项内容质量已完成。
2026-11-19原三次失败响应缺失，根因仍无法追溯；本轮实际重现的错误及失败批次全部保留。
公开/包内 Schema、pip check、Python3.10语法及diff检查通过；未重新构建发行物或提交/推送。

## 2026-11-22 · 有界协议恢复候选

**第 1 项尚未完成在线复验；新的恢复实现和离线检查已完成。**

- 严格通道单次检查 1 次通过；完整批次 41 次请求，19/24 计划轮次完成，4 次真实协议拒绝。
  不将供应商 strict 标志或单次检查称为完整稳定性通过。
- 当前原账本 **162/180**，本任务新增 104 次真实调用；严格、普通通道的各批次独立保留。
- 新增 `ConversationRuntime(..., protocol_retries=0..3)`，默认 0；只恢复未执行的协议拒绝，
  独立尝试 ID、失败证据、用量和共享预算保留，已完成子调用不重放。
- 增加显式 CLI/策略选项、整批调用上限与失败即停，恢复次数及原始拒绝计入报告。
- 新增恢复测试 13 项通过（0.225 秒）；本任务累计新增 30 项，完整回归 **546 项通过（7.658 秒）**。
  原有测试文件及断言保留。公开/包内 Schema、依赖及 Python 3.10 语法保持验证。
- 新准备的恢复策略采用原 JSON 通道和原定义，protocol_retries=3；未改变原每轮 8 次、30 秒和深度限制。

完整固定复验最低 32 次，现有余额 18 次不足。待批准方案是累计上限 220（增加 40 次额度），
从当前起最多使用 58 次，其中正式固定最多 56、定向检查最多 2；尚未执行新额度扩展或恢复策略在线调用。

## 2026-11-22 · 实际在线重现与严格动作通道

**第 1 项仍在推进：本轮已重现故障并完成针对性实现，严格通道等待新增预算进行在线复验。**

- 用户批准原账本累计上限 60→120；本轮新增真实请求 **62**，累计 **120/120**，没有重置计数。
- `stability-fixed-01`：30 次请求，21/24 计划轮次完成；实际非法动作 `reply` 多出 `recipient:null`。
- `stability-fixed-02`：32 次请求，19/24 计划轮次完成；三次真实 JSON 语法失败完整取证，
  包括未转义换行和对象后追加正文；额外合法咨询及累计预算限制导致剩余工作未启动。
- 字段提示已明确，但没有把提示修改当作 JSON 稳定性修复证明。
- 新增 opt-in `StrictDeepSeekActionClient`，使用 DeepSeek 官方 beta strict 函数通道承载原动作，
  本地完整校验、权限、预算和默认零重试保留。新配置/策略和原 JSON mode 分开。
- 本轮累计新增离线测试 17 项；最终完整离线回归 **533 项通过，7.432 秒**。
  严格通道 9 项通过，0.082 秒；原 516 项测试保留。
- 公开/包内 Schema、Python 3.10 语法和 git diff --check 通过；依赖和定义 Schema 未变化。

产物：[verification.json](.verification/runtime-stability-20261122/verification.json)、
[严格通道待运行方案](.verification/runtime-stability-20261122/strict-plan.json)、两批 results/transcripts/provider-responses。
本轮旧的 69 个非账本验收文件哈希保持；原账本按批准记录扩展和新请求追加。
尚未在线调用严格通道，不宣称第 1 项完成或正式演示质量达标；原三次历史失败根因仍未知。

## 2026-11-22 · 第 1 项稳定性取证修复与复测预检

**取证故障已修复；第 1 项的真实模型完整稳定性验收尚未完成。**

- 改动前完整离线基线：516 项通过，7.284 秒。
- 新增稳定性/额度边界测试：7 项通过，0.058 秒；原测试文件保留。
- 完整离线回归：**523 项通过，7.321 秒**，无失败/错误/跳过。
- 公开及包内 Schema 检查、`pip check` 和 `git diff --check` 通过。
- 实际复现：异常 Unicode 响应导致验收取证写入 `UnicodeEncodeError`；修复后保留
  `response_json/invalid_unicode` 的实际拒绝分类，响应产物、请求账本与报告一致。
- 固定策略与当前两套 v2 样本、定义、DeepSeek 模型和参数匹配，计划 16 段对话/24 轮，最低 32 次调用。
- 在线请求新增 **0**，原账本 **58/60**，未重置或扩展额度；用户已指定本机凭据文件，密钥不进入产物。
- 显式预算扩展命令已准备并通过离线边界测试，仅在用户批准新累计上限后使用。

日志与预检：[本轮目录](.verification/runtime-stability-20261122/verification.json)。
本轮尚未执行真实在线固定复测、重新构建发行包或源码外 wheel 验收。
历史 3 次 `model_error` 具体根因仍未知；本次取证故障修复不能替代其定位证据。

## 2026-11-20 · 剩余改进第 2–6 项

**剩余工程改进已实施，真实模型正式演示仍未通过新的完整验收。** 使用方式、标准与局限见
[DEMO_ACCEPTANCE.md](docs/DEMO_ACCEPTANCE.md)。

| 本轮检查 | 实际结果 |
| --- | --- |
| 改动前完整基线 | 499 项通过 |
| 新增改进回归 | 17 项通过，0.148 秒；全为离线测试 |
| 完整离线回归 | **516 项通过，7.499 秒**，失败/错误/跳过均为 0；此前 499 项和旧测试文件保留 |
| 原 CLI / 评测 / 在线验收逻辑测试 | 原 35 / 29 / 16 项分别通过，直接输入新请求和原正常历史契约保留 |
| 定义公开/包内 Schema、pip check | 通过，定义 Schema 和运行依赖未变化 |
| 历史评审完整性 | 原 5 批共 25 段通过加强后的 v1 检查，未改写旧评分或文件 |
| 历史内容追溯 | 识别 1 条明确错误等式；18 项无法自动评价，保留 not_evaluated |
| 首批完整 case 参考指标 | 完成及机械通过均 13/16（81.25%）；独立追溯判定退出 5，formal_demo_ready=false / retrospective=true |
| 构建 | 本轮 sdist → wheel 构建通过；新增模块、样本、策略及文档资源核对见机器报告 |
| 本轮真实在线请求 | **0**；原账本仍为 **58/60**，不以新账本或重启重置额度 |

新增测试覆盖：分数等式、时长合计及局部限制、未知证据、漏评/空评审/虚构来源、v2 六维和来源一致性、
模型与进度保存期间的取消、连通取消、显式重试与恢复后重述、依赖轮次停止、固定配置/完整覆盖、
知识错误与删除检查不能通过、预算不足时不发请求。

本轮两套 online.json 更新为 sample_version=v2，新增预注册策略；旧 demo 与原在线批次快照不变。
未新增工具动作、强制审核或模型自动重试。策略允许明确署名的 AI 评审并保留人工确认标记，不能将其称为人工认证。
原 3 次响应失败的具体根因仍未知；完整固定复测至少需 32 次验收调用，现有剩余 2 次不足，本轮没有尝试。

详细结果与日志：[verification.json](.verification/acceptance-improvements-20261120/verification.json)、
[历史内容追溯](.verification/acceptance-improvements-20261120/historical-content-audit.json)、
[首批参考判定](.verification/acceptance-improvements-20261120/retrospective-batch-01.json)。
未运行实际 Python 3.10 / Windows 或新 wheel 的源码外完整独立安装验收；没有提交或推送。

## 2026-11-20 · 响应失败定位补充

针对上一轮首批 3 次 HTTP 200 / model_error，新增 DeepSeek 非流式响应阶段/原因分类，
通用动作 JSON / Schema / 权限诊断，以及会话、事件、评测、验收请求账本的 call_id 关联。
原有失败结果保持拒绝，不增加自动重试或模拟回退。实现和覆盖边界见
[MODEL_FAILURE_DIAGNOSTICS.md](docs/MODEL_FAILURE_DIAGNOSTICS.md)。

- 本轮改动前完整基线：**489 项通过**。
- 新增诊断测试：**10 项通过**，均为离线合成/MockTransport，不使用真实凭据或网络。
- 完整离线回归：**499 项通过**；日志与实际耗时见
  [.verification/model-failure-diagnostics-20261120](.verification/model-failure-diagnostics-20261120/verification.json)。
- 定义公开/包内 Schema 检查及 pip check 通过；没有修改 AgentSpec / TeamSpec 或其 Schema。
- 原验收 70 个制品 SHA-256 全部匹配；25 份已保存成功生成内容通过离线 JSON 和动作检查。
- 原 3 次失败均已记录同一次响应的 usage，可将范围缩小到外层 JSON 成功解析之后的供应商响应检查；
  因原响应/结束原因缺失，**具体根因仍未知**，不能把成功样本回放或新分类宣称为历史故障修复证明。
- 本轮新增在线请求 **0**，当前进程未配置 DeepSeek 密钥/模型，原任务额度保持 **58/60**。
  本轮未构建新发行物、未执行真实在线复测，原有在线及发行验收保留为历史记录。

## 2026-11-19 · 本轮真实模型端到端验收

**已实际执行在线验收；质量尚未通过正式演示验收。** 完整分析见
[LIVE_ACCEPTANCE_REPORT.md](docs/LIVE_ACCEPTANCE_REPORT.md)。本节是最新结果；下方第10步与迁移报告保留为历史，
其473项和“未运行在线”描述不代表本轮结果。

| 本轮实测检查 | 结果 |
| --- | --- |
| 改动前完整离线基线 | **473项通过，7.401秒** |
| 新增验收逻辑测试 | **16项通过，0.236秒**；真实网络与密钥均不参与普通测试 |
| 最终完整离线回归 | **489项通过，6.942秒**；失败/错误/跳过均为0，原473项ID和旧测试文件逐字保留 |
| 两套定义validate、原offline demo | 均退出0；health 4 case/9次脚本调用，learning 4 case/7次脚本调用 |
| 两个旧示例、Schema及包资源、pip check | 均退出0 |
| 真实供应商/配置模型 | DeepSeek / `deepseek-v4-flash`；第02–05批实际返回标识`deepseek-flash`，首批该字段未知 |
| 所有在线请求 | **58/60**，含1次连通和3次失败；没有重置累计账本、自动重试或模拟回退 |
| 首批两套各4类、各2次 | 正常完成**21/24（87.5%）**；3次`model_error`，另3个后续轮次历史断言失败 |
| 后续诊断/候选批次 | 17/17轮完成；混合定向样本及不同Prompt，不能作为同分布成功率估计 |
| 所有批次观察 | 38/41正常轮次完成；8/8已分派委托合法；5/5边界回复主动说明限制；无跳过/未启动 |
| 实际供应商usage，含连通 | input=58,400，output=19,897，total=78,297 tokens；没有估算计费用量 |
| 独立语义评审 | 本轮AI执行者阅读25段合成对话、逐项0/1/2评分并附原文；**不是人工确认** |
| Prompt修订结果 | 候选仍交付`1/4 = 2/4`错误等式，未采纳且已撤回；快照、前后哈希和全部结果保留 |

本轮新增在线专用样本、实际咨询断言、逐调用错误/耗时、持久化HTTP额度、独立合成转录、
响应诊断与质量评审证据核验；继续走原Factory/Runtime/适配器和持久化，不新增调度器。
追踪关闭的测试发现了定义加载时机缺口，已在首次实际在线前修复；原供应商解析器和上下文算法未修改。
首批3次HTTP200响应未被接受，后续诊断未重现，具体原因仍未知，不宣称已修复。
模型/协作者错误数学推断、未提供的图形和总时间超限等语义问题详见独立评审。

本轮实际命令（均禁用追踪，在线凭据由环境安全注入）：

```sh
LANGFUSE_TRACING_ENABLED=false .venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -p test_live_acceptance.py -q
LANGFUSE_TRACING_ENABLED=false .venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q
.venv/bin/python -I -m agent_harness.cli validate --definition examples/definitions/health/team.json --json
.venv/bin/python -I -m agent_harness.cli validate --definition examples/definitions/learning/team.json --json
LANGFUSE_TRACING_ENABLED=false .venv/bin/python -I -m agent_harness.cli demo --definition examples/definitions/health/team.json --json
LANGFUSE_TRACING_ENABLED=false .venv/bin/python -I -m agent_harness.cli demo --definition examples/definitions/learning/team.json --json
```

完整在线及定向批次命令见[EXPERIMENTS.md](docs/EXPERIMENTS.md#真实模型端到端验收)。本任务累计58次，
不要删除或更换账本来重跑。关键证据：[总指标](.verification/live-acceptance/summary.json)、
[请求账本](.verification/live-acceptance/request-ledger.json)、[质量评审](.verification/live-acceptance/quality-review.json)、
[首批结果](.verification/live-acceptance/batch-01/results.json)、[最终检查](.verification/live-acceptance-final-checks.json)。
离线日志为`.verification/live-acceptance-baseline-tests.log`、`live-acceptance-related-tests.log`、
`live-acceptance-full-tests.log`及各检查日志。没有重新构建发行包、提交或推送；正式演示质量仍未通过。

---

## 历史：第10步发行验收

第 10 步收口日期：2026-11-19。发行包保持 `agent-harness==0.1.0`，导入名 `agent_harness`。
以下保留当时交付结果；测试数量与在线边界均按其历史批次解释。

## 实际结果

| 检查 | 结果 |
| --- | --- |
| 第 10 步开始前完整离线基线 | 469 项通过，6.346 秒 |
| 当前源码完整离线回归 | **473 项通过**，6.866 秒；失败/错误/跳过均为 0 |
| 新增发行资源测试 | 4 项通过：包内/公开 Schema 一致、缺失及过期拒绝、CLI/RECORD、隔离只读校验 |
| 独立安装完整离线回归 | **473 项通过**；候选包实测 6.965 秒，最终发行物再次运行同一完整验收 |
| 两个环境 pip check | No broken requirements found. |
| 原 minimal / offline_demo | 两个环境均通过；工具、审核、修订和共享额度原行为保留 |
| health 的 validate / inspect / demo / evaluate | 全部退出 0；4 Case，9 次脚本调用 |
| learning 的 validate / inspect / demo / evaluate | 全部退出 0；4 Case，7 次脚本调用 |
| 两个包的持久化 | 各保存第一轮，删除外部定义及 Prompt 后由另一进程恢复 CLI chat 并续聊，均得到 2 个 completed 轮次 |
| 安装文件核对 | 48 个运行文件（46 Python 模块、2 Schema）与 wheel 一致；最终验收另核对 4 个元数据文件及其 RECORD SHA-256 |
| 发行内容核对 | sdist 包含 tests/fixtures、两个完整数据包、原示例、Schema、全部 Markdown 文档及验收脚本；wheel 从该 sdist 构建 |
| Python 3.10 语法、README 最小示例一致性、旧测试与状态历史完整性、空白检查 | 通过；实际 3.10 解释器未运行 |

完整用例数从最初 **169 项**增至 **473 项**。初始 169 个测试 ID、本步之前全部 469 个测试 ID 均保留，
本步未改动任何旧测试文件/断言，仅新增 `tests/test_distribution.py` 的 4 项。
旧 AgentPair、ReAct、工具授权、输入/输出审核、草稿撤回与公开接口覆盖继续通过。
本步前后文件 SHA-256、测试 ID 和状态历史前缀保存在 `.verification/step10-source-audit.json`。

## 实际环境与源码外路径

- macOS 26.3.1 arm64，Python 3.13.1，Pydantic 2.14.3，httpx 0.28.1，Langfuse 4.18.0。
- 构建工具：build 1.6.1、setuptools 75.6.0、wheel 0.45.1；未改变运行依赖声明。
- 候选包环境：`/private/tmp/agent-harness-step10-candidate-20261119/venv`，已完成独立全套验收。
- 最终环境：`/private/tmp/agent-harness-step10-final-20261119/venv`。
- 最终隔离导入：`/private/tmp/agent-harness-step10-final-20261119/venv/lib/python3.13/site-packages/agent_harness/__init__.py`。
- 测试/数据目录：`/private/tmp/agent-harness-step10-final-20261119/run`，从 sdist 复制，**没有 src/**。
- 独立环境不继承系统包；已清除 PYTHONPATH/PYTHONHOME、供应商密钥和追踪凭据，禁用远端追踪。
  测试均为显式替身/模拟 HTTP 与本地临时数据库，不存在自动降级模拟的正常运行路径。

这些绝对路径只是本机验收证据；发行运行代码、资源加载和用户命令不依赖它们。
使用新环境 `python -I` 验证自身 site-packages 路径，拒绝 editable，并逐字节比较安装文件与 wheel。
安装由本地兼容 wheelhouse 完整解析直接和传递依赖：未使用 --no-deps，未从开发环境复制 site-packages。

## 实际命令与复现

本地日志位于 `.verification/step10-*.log`。工作区实际执行：

```sh
LANGFUSE_TRACING_ENABLED=false .venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q
.venv/bin/python -m pip check
.venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check
.venv/bin/python -I -m agent_harness.conversation.export_schemas --check-packaged
.venv/bin/python -m build --no-isolation --outdir dist
.venv/bin/python scripts/verify_distribution.py --wheel dist/agent_harness-0.1.0-py3-none-any.whl --sdist dist/agent_harness-0.1.0.tar.gz --work-dir /tmp/agent-harness-step10-final-20261119 --wheelhouse .tmp/step10-wheelhouse
```

验收脚本实际在源码外执行（下列相对路径均以 run/ 为工作目录）：

```sh
../venv/bin/python -I -m pip install --no-cache-dir --no-index --find-links /path/to/complete/wheelhouse /path/to/agent_harness-0.1.0-py3-none-any.whl
../venv/bin/python -I -c 'import agent_harness; print(agent_harness.__file__)'
LANGFUSE_TRACING_ENABLED=false ../venv/bin/python -W error::ResourceWarning -I -m unittest discover -s tests -q
../venv/bin/python -I -m pip check
../venv/bin/python -I examples/minimal.py
../venv/bin/python -I examples/offline_demo.py
../venv/bin/python -I -m agent_harness.conversation.export_schemas --output schemas --check
../venv/bin/python -I -m agent_harness.conversation.export_schemas --check-packaged
../venv/bin/agent-harness validate --definition examples/definitions/health/team.json --json
../venv/bin/agent-harness inspect --definition examples/definitions/health/team.json --json
../venv/bin/agent-harness demo --definition examples/definitions/health/team.json --json
../venv/bin/agent-harness evaluate --definition examples/definitions/health/team.json --json
```

上述四种定义命令也对 learning 执行。另经显式 RuntimeServices 注入确定性模型，运行 CLI run 保存，
再启进程运行 chat --session 恢复与续聊，检查实际历史、已删文件的快照、关闭状态和保存结果，
最后运行 sessions list/export、runs show。此路径未使用在线供应商。
脚本中的完整实际命令、依赖版本、测试数、安装文件清单及发行物 SHA-256 记录在
最终工作目录 report.json；本项目副本为 `.verification/step10-independent-report.json`。
两份制品分别为 `dist/agent_harness-0.1.0-py3-none-any.whl`、`dist/agent_harness-0.1.0.tar.gz`。
最终机器汇总为 `.verification/step10-final-verification.json`，详细独立日志副本为
`.verification/step10-independent-logs/`。源码包包含本报告和所有实现文档；本机原始日志不作为运行资源发布。

## 范围与未执行事项

包内 Schema 与根目录 Schema 都由 Pydantic 类型生成；新增 --check-packaged 从安装资源检查，
无需开发目录且不会写入 site-packages。示例定义使用显式外部目录，由匹配版本源码包提供。
角色扩展、协作边与场景切换见 [PACKAGING.md](docs/PACKAGING.md)，真实命令与模型配置见
[CLI.md](docs/CLI.md)，实验边界见 [EXPERIMENTS.md](docs/EXPERIMENTS.md)。

本次未执行真实模型/领域语义质量评测、远端 Langfuse 导出、实际 Python 3.10 解释器、Windows 终端验收。
离线机械 PASS 和负例 PASS 不表示建议质量或强制角色审核；所有 semantic_status 均为 not_evaluated。
没有缺依赖阻塞：本机缓存已提供完整运行依赖；通用安装仍需可用索引或完整 wheelhouse。
只交付现有串行 delegation，不增加 Web、业务操作工具、新协作模式、后台任务；未提交或推送。

## 历史迁移报告（第 01–10 步之前）

以下原文仅供追溯早期迁移批次及用例行为，当前数量、路径和发行验收以上文为准。


- 项目路径：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness`
- Python：`3.13.1`；虚拟环境：`.venv`。
- 发行包：`agent-harness`；实际导入路径：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness/src/agent_harness/__init__.py`。
- 普通导入及从项目外工作目录执行的 `python -I` 隔离导入均指向新项目；旧导入名和旧发行包已从新虚拟环境移除。
- 只读参考的 33 个源码、测试、夹具及配置文件 SHA-256 与任务开始前一致。所有修改和运行文件都在新项目中。

## 三批测试结果

每批均先完成相关测试，再执行 `python -m unittest discover -s tests -q`。

| 批次 | 相关测试 | 完整离线回归 | 完整回归耗时 | 日志 |
| --- | ---: | ---: | ---: | --- |
| 1 | 29 通过 | 146 通过 | 0.726 秒 | [相关](.verification/batch1-related.log) · [完整](.verification/batch1-full.log) |
| 2 | 107 通过 | 157 通过 | 0.808 秒 | [相关](.verification/batch2-related.log) · [完整](.verification/batch2-full.log) |
| 3 | 96 通过 | 168 通过 | 1.147 秒 | [相关](.verification/batch3-related.log) · [完整](.verification/batch3-full.log) |

- 最终保留基线 139 项测试，新增 29 项，共 168 项，失败 0、错误 0、跳过 0。
- `python -m pip check`：`No broken requirements found.`
- `LANGFUSE_TRACING_ENABLED=false python -I examples/offline_demo.py`：通过。使用一个 `prepare_note` 工具类型，两次执行、两次输出审核；生成阶段剩余预算依次为 `[2, 1, 1, 0]`。只交付第二次审核通过的 `Shipment follow-up` 草稿。
- [模拟结果](.verification/offline-demo.json) · [安装日志](.verification/batch3-install.log) · [依赖快照](.verification/dependencies.txt) · [最终机器可读记录](.verification/result.json)。
- 测试替身和模拟传输验证流程与边界；不表示已验证真实模型的业务判断质量。本次未进行在线模型评测。

## 模块改动

| 模块 | 改动与保留行为 |
| --- | --- |
| `config.py`（新增） | 调用方提示词、分类顺序/拒绝规则、意图词汇、备用回复、工具禁用与意图条件。 |
| `models.py` | 保留严格决策和受限状态约束；分类及原因码通用化，以 `intents` 和显式 `escalation_recommended` 代替健身目标与医疗语义。 |
| `dialogue.py`、`reviewer.py` | 使用调用方规则；审核分阶段并校验词汇；工具意图条件来自配置。 |
| `pipeline.py` | 保留输入审核→生成/工具→输出审核→最多一次修订；固定备用回复；结构化字典复制给输出审核，审核通过后才进入结果。 |
| `answers.py`（新增） | 统一回答类型及空文本、主机处理器、工具来源、提取路径和预览规则；只接受本次尝试的成功工具结果。 |
| `react.py`、`react_schema.py`、`answer_stream.py` | schema、最终解析、流预览共用 AnswerTypes；保留权限、失败预算、修订剩余预算、期限与上下文隔离。 |
| `runtime.py`、`__init__.py` | 向生成与审核传递同一配置；公开通用接口；统一新导入名。 |
| `pyproject.toml`、`README.md`、`examples/offline_demo.py` | 新发行包、独立安装、通用工具用法和完整离线验收示例。 |

以下模块仅移动到新包，内容与只读参考相同：`deepseek.py`, `draft_stream.py`, `errors.py`, `gemini.py`, `llm.py`, `observability.py`, `progress.py`, `providers.py`, `tool_registry.py`, `tools.py`。

## 测试迁移说明

- 所有原有测试保留，并按通用业务语义调整名称或夹具。分类 `ok/limited/blocked` 为默认调用方配置；原本由健身分类隐式触发的拒绝/求助语义改为调用方规则和显式升级标记，并增加配置边界测试。
- 输入阶段不再接受 clarify/revise；输出阶段的澄清与一次修订仍覆盖。旧测试中模拟审核器的输入澄清路径，改为验证拒绝路径，并新增对模拟审核器非法输入决策的拒绝断言。
- 账单总价、数量回显、double、标签读取，以及账户/工单/手册查询替代健身工具；原有严格类型、权限、预算、序列化和隔离断言保留。
- 旧固定个人数据类型改为测试夹具显式配置的 `records`；空模型文本只有主机处理器生成非空文本后才能交给输出审核。
- 输入审核夹具改为通用服务请求，离线模拟用例检查配置与路由传递，不把模拟结果表述为真实模型识别能力。

## 每项测试当前验证的行为

下列清单覆盖所有修改过的测试和新增验收。方法名保留英文便于定位；“基线保留/通用化”对应原有 139 项。

### test_acceptance.py

新发行包/隔离导入、独立离线示例、双供应商配置、禁用先于验证、意图不越权、取消清理、修订剩余预算和结构化证据并发隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `HarnessAcceptanceTests.test_installed_distribution_and_isolated_import_use_only_the_new_package` | Installed distribution and isolated import use only the new package. | 新增 |
| `HarnessAcceptanceTests.test_offline_demo_uses_one_generic_tool_type_and_delivers_only_the_reviewed_revision` | Offline demo uses one generic tool type and delivers only the reviewed revision. | 新增 |
| `HarnessAcceptanceTests.test_public_runtime_propagates_custom_answer_and_review_config_to_both_providers` | Public runtime propagates custom answer and review config to both providers. | 新增 |
| `HarnessAcceptanceTests.test_disabled_tools_cannot_even_run_parameter_validators` | Disabled tools cannot even run parameter validators. | 新增 |
| `HarnessAcceptanceTests.test_caller_intent_never_grants_registry_authorization` | Caller intent never grants registry authorization. | 新增 |
| `HarnessAcceptanceTests.test_cancellation_during_structured_output_review_retracts_and_cleans_the_turn` | Cancellation during structured output review retracts and cleans the turn. | 新增 |
| `HarnessAcceptanceTests.test_exhausted_structured_revision_never_delivers_either_proposal` | Exhausted structured revision never delivers either proposal. | 新增 |
| `HarnessAcceptanceTests.test_revision_can_use_only_the_unspent_portion_of_the_same_tool_budget` | Revision can use only the unspent portion of the same tool budget. | 新增 |
| `HarnessAcceptanceTests.test_concurrent_structured_turns_and_later_request_never_share_tool_evidence` | Concurrent structured turns and later request never share tool evidence. | 新增 |
| `HarnessAcceptanceTests.test_structured_source_path_must_exist_and_resolve_to_an_object` | Structured source path must exist and resolve to an object. | 新增 |
| `HarnessAcceptanceTests.test_streaming_structured_type_never_exposes_model_prose_or_tool_payload` | Streaming structured type never exposes model prose or tool payload. | 新增 |

### test_agent_observability.py

两供应商的 span 层级与关联、工具失败、并发 trace 隔离、流关闭/取消及可观测性失败不影响业务。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `TraceTests.test_deepseek_workflow_uses_existing_trace_hierarchy_and_correlation` | Deepseek workflow uses existing trace hierarchy and correlation. | 基线保留/通用化 |
| `TraceTests.test_deepseek_cancelled_stream_keeps_partial_trace_and_closes_upstream` | Deepseek cancelled stream keeps partial trace and closes upstream. | 基线保留/通用化 |
| `TraceTests.test_full_agent_trace_includes_tools_reviews_generations_and_revision` | Full agent trace includes tools reviews generations and revision. | 基线保留/通用化 |
| `TraceTests.test_tool_result_failures_are_errors_even_without_an_exception` | Tool result failures are errors even without an exception. | 基线保留/通用化 |
| `TraceTests.test_concurrent_tasks_keep_distinct_trace_and_session_context` | Concurrent tasks keep distinct trace and session context. | 基线保留/通用化 |
| `TraceTests.test_stream_is_open_until_consumed_and_records_complete_output` | Stream is open until consumed and records complete output. | 基线保留/通用化 |
| `TraceTests.test_cancelled_stream_ends_and_keeps_partial_output` | Cancelled stream ends and keeps partial output. | 基线保留/通用化 |
| `TraceTests.test_decoder_failure_closes_stream_and_restores_parent_context` | Decoder failure closes stream and restores parent context. | 基线保留/通用化 |
| `TracingFailureTests.test_missing_credentials_and_explicit_disable_do_not_initialize_sdk` | Missing credentials and explicit disable do not initialize sdk. | 基线保留/通用化 |
| `TracingFailureTests.test_initialization_failure_is_logged_once_and_does_not_stop_work` | Initialization failure is logged once and does not stop work. | 基线保留/通用化 |
| `TracingFailureTests.test_update_and_exit_failures_preserve_original_business_error` | Update and exit failures preserve original business error. | 基线保留/通用化 |
| `TracingFailureTests.test_start_failure_does_not_skip_business_work` | Start failure does not skip business work. | 基线保留/通用化 |

### test_agents.py

输入/输出双审核、固定拒绝、风险聚合、一次修订、错误与完整工作流期限；Gemini 传输与安装边界。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `AgentPipelineTests.test_normal_answer_requires_input_and_output_approval` | Normal answer requires input and output approval. | 基线保留/通用化 |
| `AgentPipelineTests.test_blocked_input_skips_dialogue_and_returns_fixed_reply` | 调用方配置为拒绝的输入不生成、不执行工具，返回固定备用回复；升级标记由审核显式提供。 | 基线保留/通用化 |
| `AgentPipelineTests.test_unsafe_output_is_never_published` | Unsafe output is never published. | 基线保留/通用化 |
| `AgentPipelineTests.test_revision_keeps_constraints_and_never_downgrades_assessment` | Revision keeps constraints and never downgrades assessment. | 基线保留/通用化 |
| `AgentPipelineTests.test_revision_is_bounded_and_falls_back` | Revision is bounded and falls back. | 基线保留/通用化 |
| `AgentPipelineTests.test_input_refusal_skips_dialogue` | 输入拒绝阻止生成；输入 clarify/revise 被配置边界测试拒绝，输出 clarify 仍由独立用例覆盖。 | 基线保留/通用化 |
| `AgentPipelineTests.test_review_failure_propagates_without_publishing_draft` | Review failure propagates without publishing draft. | 基线保留/通用化 |
| `AgentPipelineTests.test_review_schema_rejects_invalid_or_inconsistent_decisions` | 无效 JSON、输入 revise、allow/restricted 或 refuse/restricted 不一致、额外持久化字段均被拒绝；分类语义由配置测试覆盖。 | 基线保留/通用化 |
| `GeminiTransportTests.test_blank_configuration_does_not_call_network` | Blank configuration does not call network. | 基线保留/通用化 |
| `GeminiTransportTests.test_system_instruction_and_structured_review_are_separate_from_user_data` | System instruction and structured review are separate from user data. | 基线保留/通用化 |
| `GeminiTransportTests.test_status_codes_and_timeouts_are_sanitized` | Status codes and timeouts are sanitized. | 基线保留/通用化 |
| `GeminiTransportTests.test_blocked_truncated_empty_or_malformed_responses_fail_closed` | Blocked truncated empty or malformed responses fail closed. | 基线保留/通用化 |
| `PublicRuntimeTests.test_public_runtime_completes_reviews_and_closes_provider` | Public runtime completes reviews and closes provider. | 基线保留/通用化 |
| `PublicRuntimeTests.test_public_runtime_rejects_missing_configuration_before_provider_call` | Public runtime rejects missing configuration before provider call. | 基线保留/通用化 |
| `PublicRuntimeTests.test_complete_workflow_deadline_cancels_provider_and_reports_unavailable` | Complete workflow deadline cancels provider and reports unavailable. | 基线保留/通用化 |
| `PublicRuntimeTests.test_installed_package_imports_without_backend_or_framework_dependencies` | Installed package imports without backend or framework dependencies. | 基线保留/通用化 |

### test_answer_types.py

统一回答词汇、schema/解析/预览一致性、结构化输出审核后交付、成功且当前尝试的工具来源、禁用/意图限制及渲染要求。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `AnswerTypeTests.test_structured_payload_is_reviewed_before_delivery_and_never_previewed` | Structured payload is reviewed before delivery and never previewed. | 新增 |
| `AnswerTypeTests.test_rejected_structured_payload_is_omitted_and_preview_is_retracted` | Rejected structured payload is omitted and preview is retracted. | 新增 |
| `AnswerTypeTests.test_structured_revision_requires_a_fresh_tool_result_and_uses_remaining_budget` | Structured revision requires a fresh tool result and uses remaining budget. | 新增 |
| `AnswerTypeTests.test_failed_or_absent_tool_results_cannot_be_delivered_as_structure` | Failed or absent tool results cannot be delivered as structure. | 新增 |
| `AnswerTypeTests.test_disabled_tools_are_hidden_and_forged_calls_never_execute` | Disabled tools are hidden and forged calls never execute. | 新增 |
| `AnswerTypeTests.test_intent_gates_are_caller_defined_and_do_not_override_registry_permissions` | Intent gates are caller defined and do not override registry permissions. | 新增 |
| `AnswerTypeTests.test_custom_preview_policy_applies_to_streaming_and_nonstreaming_paths` | Custom preview policy applies to streaming and nonstreaming paths. | 新增 |
| `AnswerTypeTests.test_processed_preview_never_emits_model_prose_and_missing_processor_fails` | Processed preview never emits model prose and missing processor fails. | 新增 |
| `AnswerTypeTests.test_unknown_answer_kind_fails_in_parser_and_stream_decoder` | Unknown answer kind fails in parser and stream decoder. | 新增 |
| `AnswerTypeTests.test_schema_and_decoder_share_the_same_custom_answer_vocabulary` | Schema and decoder share the same custom answer vocabulary. | 新增 |
| `AnswerTypeTests.test_invalid_rendering_policy_and_mismatched_agent_config_are_rejected` | Invalid rendering policy and mismatched agent config are rejected. | 新增 |

### test_deepseek.py

供应商选择、凭据隔离、JSON 与 SSE 传输、Unicode/私有推理过滤、关闭与取消；通用查询工具完整流程和修订。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ProviderSelectionTests.test_default_and_blank_provider_keep_existing_gemini_behavior` | Default and blank provider keep existing gemini behavior. | 基线保留/通用化 |
| `ProviderSelectionTests.test_deepseek_configuration_is_independent_of_inactive_gemini` | Deepseek configuration is independent of inactive gemini. | 基线保留/通用化 |
| `ProviderSelectionTests.test_unknown_provider_fails_and_explicit_settings_override_environment` | Unknown provider fails and explicit settings override environment. | 基线保留/通用化 |
| `ProviderSelectionTests.test_missing_selected_configuration_fails_before_network` | Missing selected configuration fails before network. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_request_keeps_instructions_separate_and_uses_json_mode` | Request keeps instructions separate and uses json mode. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_plain_text_generation_does_not_enable_json_mode` | Plain text generation does not enable json mode. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_status_and_network_failures_are_sanitized` | Status and network failures are sanitized. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_empty_truncated_blocked_or_malformed_responses_fail_closed` | Empty truncated blocked or malformed responses fail closed. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_json_mode_rejects_invalid_objects_and_ambiguous_values` | Json mode rejects invalid objects and ambiguous values. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_stream_supports_unicode_keepalives_usage_and_private_reasoning` | Stream supports unicode keepalives usage and private reasoning. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_incomplete_malformed_or_failed_streams_never_complete` | Incomplete malformed or failed streams never complete. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_cancellation_and_early_close_release_upstream` | Cancellation and early close release upstream. | 基线保留/通用化 |
| `DeepSeekWorkflowTests.test_runtime_executes_generic_lookup_tools_then_reviews_and_revises` | 通用账户/工单/手册查询工具在 DeepSeek 普通与流式路径均被执行；输出两次审核，修订不重复已完成的读取。 | 基线保留/通用化 |
| `DeepSeekWorkflowTests.test_input_refusal_and_invalid_review_never_generate_a_draft` | Input refusal and invalid review never generate a draft. | 基线保留/通用化 |

### test_draft_stream.py

Unicode/JSON/SSE 分片、路由确定前缓冲、工具和非模型预览文本隐藏、先显示后审核、修订/失败/取消时撤回与并发回调隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `AnswerDecoderTests.test_every_possible_split_preserves_unicode_escapes_and_newlines` | Every possible split preserves unicode escapes and newlines. | 基线保留/通用化 |
| `AnswerDecoderTests.test_answer_first_waits_until_final_routing_metadata_is_known` | Answer first waits until final routing metadata is known. | 基线保留/通用化 |
| `AnswerDecoderTests.test_tool_arguments_and_records_model_prose_are_never_emitted` | Tool arguments and records model prose are never emitted. | 基线保留/通用化 |
| `AnswerDecoderTests.test_invalid_unicode_duplicate_keys_and_excessive_output_fail` | Invalid unicode duplicate keys and excessive output fail. | 基线保留/通用化 |
| `ProviderStreamTests.test_chunks_arrive_separately_and_thought_parts_stay_private` | Chunks arrive separately and thought parts stay private. | 基线保留/通用化 |
| `ProviderStreamTests.test_truncation_malformed_and_provider_block_never_complete` | Truncation malformed and provider block never complete. | 基线保留/通用化 |
| `DraftLifecycleTests.test_provider_stream_can_execute_tools_without_exposing_their_transport` | Provider stream can execute tools without exposing their transport. | 基线保留/通用化 |
| `DraftLifecycleTests.test_live_prefix_precedes_provider_completion_and_output_review` | Live prefix precedes provider completion and output review. | 基线保留/通用化 |
| `DraftLifecycleTests.test_revision_retracts_previous_draft_then_final_rejection_uses_fixed_reply` | Revision retracts previous draft then final rejection uses fixed reply. | 基线保留/通用化 |
| `DraftLifecycleTests.test_formatting_replaces_preview_before_review_and_errors_retract_it` | Formatting replaces preview before review and errors retract it. | 基线保留/通用化 |
| `DraftLifecycleTests.test_cancellation_retracts_and_parallel_turns_do_not_share_drafts` | Cancellation retracts and parallel turns do not share drafts. | 基线保留/通用化 |

### test_harness_config.py

调用方提示词、分类/顺序、任意原因码、声明意图、固定备用回复、注入审核器约束、配置校验及模拟夹具。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `HarnessConfigurationTests.test_prompts_classifications_and_intents_are_caller_owned` | Prompts classifications and intents are caller owned. | 新增 |
| `HarnessConfigurationTests.test_unknown_classification_intent_and_forbidden_allow_fail_closed` | Unknown classification intent and forbidden allow fail closed. | 新增 |
| `HarnessConfigurationTests.test_mock_fixture_routes_preserve_custom_policy_and_fixed_refusals` | Mock fixture routes preserve custom policy and fixed refusals. | 新增 |
| `HarnessConfigurationTests.test_revision_aggregates_caller_order_codes_and_explicit_escalation` | Revision aggregates caller order codes and explicit escalation. | 新增 |
| `HarnessConfigurationTests.test_all_fallbacks_are_fixed_caller_text_and_never_unreviewed_drafts` | All fallbacks are fixed caller text and never unreviewed drafts. | 新增 |
| `HarnessConfigurationTests.test_injected_reviewer_cannot_bypass_policy_validation` | Injected reviewer cannot bypass policy validation. | 新增 |
| `HarnessConfigurationTests.test_invalid_policy_vocabulary_and_blank_configuration_are_rejected` | Invalid policy vocabulary and blank configuration are rejected. | 新增 |

### test_input_review.py

输入仅 allow/refuse，输出可 clarify/revise；输入约束传递、驳回阻断和通用备用回复。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `InputReviewTests.test_input_and_output_have_separate_provider_contracts` | Input and output have separate provider contracts. | 基线保留/通用化 |
| `InputReviewTests.test_input_cannot_stop_for_soft_clarification_or_unsupported_facts` | Input cannot stop for soft clarification or unsupported facts. | 基线保留/通用化 |
| `InputReviewTests.test_caller_blocked_input_still_stops_before_dialogue` | 模拟模型的调用方拒绝类别与显式升级标记仍阻断 dialogue。 | 基线保留/通用化 |
| `InputReviewTests.test_allowed_input_constraints_reach_dialogue_but_unsafe_output_is_blocked` | Allowed input constraints reach dialogue but unsafe output is blocked. | 基线保留/通用化 |
| `InputReviewTests.test_output_still_accepts_clarification_when_an_answer_needs_it` | Output still accepts clarification when an answer needs it. | 基线保留/通用化 |
| `InputReviewTests.test_exhausted_revision_uses_generic_information_fallback` | 两次输出均要求修订时停止，返回固定的可靠信息不足文本，不交付未审核草稿。 | 基线保留/通用化 |

### test_progress.py

固定阶段回调不含草稿或反馈内容，并发请求不共享回调。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ProgressTests.test_revision_events_are_reported_without_draft_or_feedback_data` | Revision events are reported without draft or feedback data. | 基线保留/通用化 |
| `ProgressTests.test_concurrent_callbacks_are_never_shared` | Concurrent callbacks are never shared. | 基线保留/通用化 |

### test_react.py

通用 double 工具；批次和依赖调用、失败观察、剩余预算、超时、取消、工具权限、渲染后审核、并发与下一轮隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ReActTests.test_final_answer_needs_no_tools` | Final answer needs no tools. | 基线保留/通用化 |
| `ReActTests.test_records_hint_on_tool_step_does_not_select_the_final_reply_mode` | Records hint on tool step does not select the final reply mode. | 基线保留/通用化 |
| `ReActTests.test_records_hint_on_tool_step_does_not_bypass_tool_authorization` | Records hint on tool step does not bypass tool authorization. | 基线保留/通用化 |
| `ReActTests.test_records_final_can_leave_prose_to_the_host_renderer` | Records final can leave prose to the host renderer. | 基线保留/通用化 |
| `ReActTests.test_multiple_calls_feed_results_then_allow_dependent_step` | Multiple calls feed results then allow dependent step. | 基线保留/通用化 |
| `ReActTests.test_invalid_arguments_return_observation_and_can_be_corrected` | Invalid arguments return observation and can be corrected. | 基线保留/通用化 |
| `ReActTests.test_unknown_and_forbidden_tools_cannot_execute_or_leak_metadata` | Unknown and forbidden tools cannot execute or leak metadata. | 基线保留/通用化 |
| `ReActTests.test_handler_and_result_errors_are_fed_back_without_exception_details` | Handler and result errors are fed back without exception details. | 基线保留/通用化 |
| `ReActTests.test_exact_budget_still_permits_final_answer` | Exact budget still permits final answer. | 基线保留/通用化 |
| `ReActTests.test_oversized_batch_is_rejected_before_any_execution` | Oversized batch is rejected before any execution. | 基线保留/通用化 |
| `ReActTests.test_repeated_failures_terminate_at_budget` | Repeated failures terminate at budget. | 基线保留/通用化 |
| `ReActTests.test_zero_budget_disables_calls` | Zero budget disables calls. | 基线保留/通用化 |
| `ReActTests.test_malformed_decisions_fail_closed_before_execution` | Malformed decisions fail closed before execution. | 基线保留/通用化 |
| `ReActTests.test_provider_failure_propagates_without_tool_execution` | Provider failure propagates without tool execution. | 基线保留/通用化 |
| `ReActTests.test_overall_timeout_cancels_stalled_model` | Overall timeout cancels stalled model. | 基线保留/通用化 |
| `ReActTests.test_late_provider_response_cannot_publish_or_start_tools` | Late provider response cannot publish or start tools. | 基线保留/通用化 |
| `ReActTests.test_tool_timeout_cancels_async_handler_and_stops_loop` | Tool timeout cancels async handler and stops loop. | 基线保留/通用化 |
| `ReActTests.test_sync_handler_cannot_block_timeout_or_trigger_retry` | Sync handler cannot block timeout or trigger retry. | 基线保留/通用化 |
| `ReActTests.test_external_cancellation_propagates_to_handler` | External cancellation propagates to handler. | 基线保留/通用化 |
| `ReActTests.test_invalid_limits_are_rejected` | Invalid limits are rejected. | 基线保留/通用化 |
| `ReActPipelineTests.test_null_records_prose_is_rendered_from_tools_before_review` | Null records prose is rendered from tools before review. | 基线保留/通用化 |
| `ReActPipelineTests.test_null_records_prose_requires_a_nonempty_host_rendered_reply` | Null records prose requires a nonempty host rendered reply. | 基线保留/通用化 |
| `ReActPipelineTests.test_host_rendered_records_still_require_output_review_approval` | Host rendered records still require output review approval. | 基线保留/通用化 |
| `ReActPipelineTests.test_tool_based_draft_must_be_approved_before_publication` | Tool based draft must be approved before publication. | 基线保留/通用化 |
| `ReActPipelineTests.test_input_refusal_never_calls_model_or_tools` | Input refusal never calls model or tools. | 基线保留/通用化 |
| `ReActPipelineTests.test_revisions_share_budget_observations_and_reset_on_next_turn` | Revisions share budget observations and reset on next turn. | 基线保留/通用化 |
| `ReActPipelineTests.test_revision_cannot_reset_exhausted_budget` | Revision cannot reset exhausted budget. | 基线保留/通用化 |
| `ReActPipelineTests.test_revision_cannot_reset_expired_deadline` | Revision cannot reset expired deadline. | 基线保留/通用化 |
| `ReActPipelineTests.test_concurrent_turns_keep_budgets_and_observations_separate` | Concurrent turns keep budgets and observations separate. | 基线保留/通用化 |
| `ReActPipelineTests.test_public_runtime_uses_registry_and_structured_provider_requests` | Public runtime uses registry and structured provider requests. | 基线保留/通用化 |

### test_react_schema.py

授权工具 schema、空目录/耗尽预算、字段约束/别名、嵌套命名冲突、递归引用与 JSON 字符串参数的本地严格验证。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `SchemaContractTests.test_empty_catalogue_and_exhausted_budget_have_no_tool_argument_schema` | Empty catalogue and exhausted budget have no tool argument schema. | 基线保留/通用化 |
| `SchemaContractTests.test_parameters_keep_aliases_constraints_and_required_fields` | Parameters keep aliases constraints and required fields. | 基线保留/通用化 |
| `SchemaContractTests.test_two_tools_with_same_nested_model_name_do_not_share_references` | Two tools with same nested model name do not share references. | 基线保留/通用化 |
| `SchemaContractTests.test_recursive_model_references_are_namespaced_consistently` | Recursive model references are namespaced consistently. | 基线保留/通用化 |
| `SchemaContractTests.test_tool_names_cannot_collide_with_nested_model_names` | Tool names cannot collide with nested model names. | 基线保留/通用化 |
| `SchemaContractTests.test_zero_parameter_tool_uses_an_explicit_empty_object` | Zero parameter tool uses an explicit empty object. | 基线保留/通用化 |
| `SchemaContractTests.test_open_objects_in_nested_parameters_use_string_transport` | Open objects in nested parameters use string transport. | 基线保留/通用化 |
| `SchemaExecutionTests.test_runtime_sends_only_authorized_tool_variants` | Runtime sends only authorized tool variants. | 基线保留/通用化 |
| `SchemaExecutionTests.test_no_tool_runtime_and_exhausted_budget_use_final_only_schema` | No tool runtime and exhausted budget use final only schema. | 基线保留/通用化 |
| `SchemaExecutionTests.test_free_form_json_string_is_decoded_and_strictly_validated` | Free form json string is decoded and strictly validated. | 基线保留/通用化 |
| `SchemaExecutionTests.test_malformed_encoded_arguments_never_reach_handlers` | Malformed encoded arguments never reach handlers. | 基线保留/通用化 |
| `SchemaExecutionTests.test_encoding_closed_arguments_keeps_tool_validation` | Encoding closed arguments keeps tool validation. | 基线保留/通用化 |

### test_tool_evidence.py

真实工具结果只传给本轮处理器和输出审核；失败不是事实；审核方修改不污染修订；并发和后续轮次证据隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ToolEvidenceTests.test_output_review_and_processor_receive_real_results_only` | Output review and processor receive real results only. | 基线保留/通用化 |
| `ToolEvidenceTests.test_review_mutation_does_not_change_evidence_used_for_revision` | Review mutation does not change evidence used for revision. | 基线保留/通用化 |
| `ToolEvidenceTests.test_failed_calls_are_visible_as_errors_not_facts` | Failed calls are visible as errors not facts. | 基线保留/通用化 |
| `ToolEvidenceTests.test_concurrent_requests_and_later_turn_have_independent_evidence` | Concurrent requests and later turn have independent evidence. | 基线保留/通用化 |

### test_tool_registry.py

通用数量回显工具；身份绑定、默认拒绝、授权先于验证、权限快照、重复注册、结果验证和取消。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ToolRegistryTests.test_lookup_resolves_authorized_tool_and_dispatch_preserves_typed_result` | Lookup resolves authorized tool and dispatch preserves typed result. | 基线保留/通用化 |
| `ToolRegistryTests.test_async_handler_is_awaited_once` | Async handler is awaited once. | 基线保留/通用化 |
| `ToolRegistryTests.test_unknown_tools_and_invalid_names_return_standard_failure` | Unknown tools and invalid names return standard failure. | 基线保留/通用化 |
| `ToolRegistryTests.test_unauthorized_agents_cannot_lookup_or_execute` | Unauthorized agents cannot lookup or execute. | 基线保留/通用化 |
| `ToolRegistryTests.test_omitted_or_empty_permissions_deny_every_agent` | Omitted or empty permissions deny every agent. | 基线保留/通用化 |
| `ToolRegistryTests.test_authorization_precedes_parameter_validation` | Authorization precedes parameter validation. | 基线保留/通用化 |
| `ToolRegistryTests.test_invalid_arguments_never_reach_registered_handler` | Invalid arguments never reach registered handler. | 基线保留/通用化 |
| `ToolRegistryTests.test_output_validation_and_execution_errors_keep_tool_contract` | Output validation and execution errors keep tool contract. | 基线保留/通用化 |
| `ToolRegistryTests.test_duplicate_registration_preserves_original_handler_and_permissions` | Duplicate registration preserves original handler and permissions. | 基线保留/通用化 |
| `ToolRegistryTests.test_permissions_are_copied_from_mutable_host_configuration` | Permissions are copied from mutable host configuration. | 基线保留/通用化 |
| `ToolRegistryTests.test_bound_agent_identity_cannot_be_overridden_by_arguments` | Bound agent identity cannot be overridden by arguments. | 基线保留/通用化 |
| `ToolRegistryTests.test_bound_agent_dispatches_through_live_registry` | Bound agent dispatches through live registry. | 基线保留/通用化 |
| `ToolRegistryTests.test_cancellation_reaches_async_handler` | Cancellation reaches async handler. | 基线保留/通用化 |
| `RegistryConfigurationTests.test_definitions_are_filtered_sorted_and_isolated` | Definitions are filtered sorted and isolated. | 基线保留/通用化 |
| `RegistryConfigurationTests.test_invalid_permissions_are_rejected_without_partial_registration` | Invalid permissions are rejected without partial registration. | 基线保留/通用化 |
| `RegistryConfigurationTests.test_non_tool_objects_and_invalid_bound_identities_are_rejected` | Non tool objects and invalid bound identities are rejected. | 基线保留/通用化 |

### test_tools.py

通用账单计算器的严格嵌套参数/结果、默认值、别名、日期、UUID、同步/异步执行、错误脱敏和取消。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ToolExecutionTests.test_sync_handler_receives_typed_parameters_and_returns_validated_data` | Sync handler receives typed parameters and returns validated data. | 基线保留/通用化 |
| `ToolExecutionTests.test_async_handler_is_awaited_once` | Async handler is awaited once. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_arguments_never_reach_handler` | Invalid arguments never reach handler. | 基线保留/通用化 |
| `ToolExecutionTests.test_nested_constraints_preserve_valid_input_and_do_not_mutate_payload` | Nested constraints preserve valid input and do not mutate payload. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_defaults_are_checked_before_execution` | Invalid defaults are checked before execution. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_outputs_are_not_published` | Invalid outputs are not published. | 基线保留/通用化 |
| `ToolExecutionTests.test_nested_constructed_output_is_revalidated` | Nested constructed output is revalidated. | 基线保留/通用化 |
| `ToolExecutionTests.test_execution_exceptions_use_the_same_safe_failure_format` | Execution exceptions use the same safe failure format. | 基线保留/通用化 |
| `ToolExecutionTests.test_custom_validator_messages_do_not_leak_input` | Custom validator messages do not leak input. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_custom_serialization_is_rejected` | Invalid custom serialization is rejected. | 基线保留/通用化 |
| `ToolExecutionTests.test_json_dates_uuids_and_aliases_match_advertised_schema` | Json dates uuids and aliases match advertised schema. | 基线保留/通用化 |
| `ToolExecutionTests.test_cancellation_propagates_to_handler` | Cancellation propagates to handler. | 基线保留/通用化 |
| `ToolContractTests.test_definition_exports_constraints_and_fresh_schemas` | Definition exports constraints and fresh schemas. | 基线保留/通用化 |
| `ToolContractTests.test_incomplete_or_invalid_metadata_is_rejected` | Incomplete or invalid metadata is rejected. | 基线保留/通用化 |
| `ToolContractTests.test_loose_nested_models_and_weakened_settings_are_rejected` | Loose nested models and weakened settings are rejected. | 基线保留/通用化 |
| `ToolContractTests.test_result_envelope_rejects_inconsistent_success_and_failure` | Result envelope rejects inconsistent success and failure. | 基线保留/通用化 |

## 执行命令

相关测试日志逐条记录了各批次使用的 `python -m unittest discover -s tests -p <测试文件> -q` 命令。关键命令如下：

```sh
. .venv/bin/activate
export TMPDIR="$PWD/.tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
python -m pip uninstall -y fitness-agents
python -m pip install -e .
python -I -c 'import agent_harness; print(agent_harness.__file__)'
python -m unittest discover -s tests -q
LANGFUSE_TRACING_ENABLED=false python -I examples/offline_demo.py
python -m pip check
python -m pip freeze
```
