# 工作流审核与有限修订（P4）

P4 在 P1 执行器、P2 PostgreSQL 服务与 P3 页面上实现完整学习模板。普通图保持无环；只有声明的修订节点能沿专用 feedback 边回到本区域审核节点。所有模型、工具与协议恢复共用本次任务原有预算和期限。

## 复现受控路径

不需要数据库或模型密钥的内核例子：

```sh
python -m pip install -e '.[workflow]'
python examples/workflow_review_demo.py --scenario revise
python examples/workflow_review_demo.py --scenario pass
python examples/workflow_review_demo.py --scenario exhaust
python examples/workflow_review_demo.py --scenario reject
python examples/workflow_review_demo.py --scenario revise --without-tools
```

这些明确的模型夹具只用于工程验证，不代表真实模型的内容质量审核通过。工具走正式目录、授权、执行和证据路径，question_bank 仍是固定模拟题库，sum_minutes 执行实际纯函数。

| 夹具 | 路径与结果 | 默认学习模板的模型／工具／Agent 次数 |
| --- | --- | --- |
| `learning_pass_v1` | 15 分钟初稿 → 检查通过 → 独立审核批准 → 交付 | 4 / 2 / 3 |
| `learning_revise_v1` | 18 分钟初稿 → 检查阻断、未调用审核模型 → 修订为 15 → 重新检查和审核 → 交付 | 6 / 4 / 5 |
| `learning_exhaust_v1` | 18 → 17，仍超限 → 修订次数耗尽，不交付 | 5 / 4 / 5 |
| `learning_reject_v1` | 程序检查通过 → 独立审核 refuse → 不交付 | 4 / 2 / 3 |

默认最多修订 1 次。关闭生成／修订节点内部工具后，18→15 路径为 4 次模型尝试、0 次工具、5 个 Agent 步骤。第一次检查阻断仍是一条真实审核节点执行，但没有模型尝试。

正式工作台按 [服务指南](SERVICE_AND_STORAGE.md) 启动，打开 [本地工作台](http://127.0.0.1:8321/)：新建「完整学习审核模板」→ 校验 → 使用应用 → 选择上述夹具 → 提交 → 查看「候选、检查与独立审核」。运行设置可调整最多修订次数 0–3；零次会直接走耗尽出口。保存版本后可从固定版本再次运行，后续草稿变化不影响它。

## 编译和执行约束

修订区域通过 RevisionRegionSpec 明确候选来源、审核、条件、修订、feedback 边、最多次数、检查和审核指令。首版采用闭合拓扑：初稿→审核→条件，通过直接进入成功结束，revise 进入修订并反馈，reject 直接进入失败结束。区域不能重叠、嵌套、存在侧入口或普通反馈环；通过值必须是 pass。审核角色与候选生成／修订角色不同，审核节点关闭内部工具调用。

初稿与修订必须使用相同的候选对象 Schema。审核和修订读 `revision.candidate`，修订还明确读取 feedback；不能通过普通节点引用继续使用旧候选。反馈边之外仍验证拓扑、前序支配和 Schema 包含关系。

每次候选和节点执行都有独立 ID，旧执行不会被覆盖。修订产生新候选并清除当前批准；route 和修订节点入口分别检查剩余次数。成功出口必须读取所属区域的整个 approved_candidate。区域存在时，取消全局 require_approval 也不能绕过它；普通流程若声明 require_approval 则同样必须配置审核区域。审核后需要再生成或润色时，应将新输出声明为待审候选重新进入审核，不能沿批准分支追加模型输出。

## 程序检查与独立审核

`sum_lte-1` 使用声明的 candidate_items_path、value_path、reported_total_path 和冻结约束 limit_ref：

1. 读取非空分段及非负整数值，独立求和。
2. 核对报告 total 与实际合计一致，并确认合计不超过正整数上限。
3. 缺失、空集合或无法判断记录为 unknown；required 检查 failed 或 unknown 均不能批准。失败走 revise，未知走 reject。

检查记录绑定候选 ID、候选哈希和规则哈希，保存实际合计、报告合计、上限、规则版本和原因。必要检查已阻断时不会伪造模型审核调用。

必要检查通过后，工作流调用公共模型接口获取独立响应。复用未改变的 `conversation.delivery.ReviewVerdict`、ReviewAssessment、ReviewEvidence 和 parse_review，保留知识正确性、约束满足、任务完成度及精确原文。旧 `allow/revise/refuse` 仅在工作流适配层映射为 `pass/revise/reject`。unknown 或失败的判断不能 allow，候选 ID 和证据摘录都必须与真实请求一致。

工作流响应外层为 `{"review": ReviewVerdict, "tool_evidence": [...]}`，没有修改旧审核枚举。每条工具引用包含 call_id、candidate_path、result_path 和 excerpt；旧协议的 consultation 来源对应宿主提供的真实工具记录。宿主只接纳本候选执行及明确消费的前序节点数据中的成功调用，检查 run、状态、计次和引用路径，且摘录须同时出现在实际结果和候选使用字段。失败记录、模型自述、虚构 call_id 和旧候选私有工具调用均不能作为当前工具事实。工具成功不能代替 required 检查或独立批准。

## 精确交付与存储

批准绑定 run_id、实际版本／预览快照 ID、语义哈希、区域、候选 ID／execution_id／哈希、规则哈希、检查 IDs、审核 execution_id 和实际 attempt_id。服务端与纯内核使用同一个审核审计函数；成功结束时重新求值检查，从冻结输入重新核对审核输入，并核对实际模型响应、角色、档案、判断和工具引用。最终对象通过规范化 JSON 哈希比较，不能利用 Python 的 `5 == 5.0` 或 `True == 1` 混淆类型后复用批准。

PostgreSQL 最终事务再次读取已保存证据并核对这些绑定，再确认成功输出。批准已存在但最终写入失败时，任务仍不会返回完成；页面明确显示未确认交付。证据保存失败不会切换存储、重放调用或制造最终回复。

升级 P3 数据库前先停止旧 worker，再明确运行：

```sh
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
```

新增迁移 `002_review.sql` 增加 candidates、checks、reviews、approvals 和任务 approval_id，使用归属外键和不可变触发器；原 `001_platform.sql` 校验和不变。历史普通图继续使用 workflow-1.0 编译计划与哈希，修订图使用 workflow-1.1；P3 已保存版本无需改写。

新增只读证据接口，统一 `/api/v1` 前缀：

| 路径 | 内容 |
| --- | --- |
| `GET /runs/{id}/candidates` | 所有候选、前版关联、修订序号、内容、哈希、实际工具来源 |
| `GET /runs/{id}/checks` | 每版候选的程序检查及实际数值 |
| `GET /runs/{id}/reviews` | 检查阻断或真实审核判断、原文依据、实际模型尝试及工具引用 |
| `GET /runs/{id}/approvals` | 不可变批准凭据 |

原 executions、model-attempts、tool-executions 和 snapshot 接口继续保留。无效的审核响应保留在模型尝试中，不能冒充有效审核或批准。

## 验证与范围

实际检查与日志索引见 [实施记录](IMPLEMENTATION_STATUS.md)。P4 包含四条真实服务端模拟路径、零次和三次修订、未知检查、错误候选／审核来源、篡改最终对象／规则／输入、伪造和过期工具证据、失败工具、修订额度共享、审核格式恢复、批准写入失败、数据库不可变性与最终事务复核，以及正式页面的桌面／窄屏和刷新读取。

本阶段仍只开放 simulate。真实模型、累计预算、取消竞争、完整任务恢复和 SSE 依赖 P5；旧演示迁移依赖 P6。没有发起真实供应商请求，没有把工程验证写成语义质量结论。
