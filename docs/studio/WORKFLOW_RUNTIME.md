# 配置驱动执行内核（P1）

P1 提供独立 Python 编译与执行接口。画布连线决定执行路径，输入映射决定数据来源；模型、工具注册和结果保存由宿主注入。P1 基础图支持开始、生成 Agent、工具、条件与结束节点；P4 已扩展独立审核、闭合修订区域与精确批准交付，完整说明见 [审核指南](WORKFLOW_REVIEW.md)。

## 运行离线例子

```sh
python -m pip install -e '.[workflow]'
python examples/workflow_demo.py
```

示例读取原 `tool-node.workflow.json`，实际路径为 start → bank → generate → success：

1. 题库工具节点读取三道固定分数样题，仅用于模拟模式。
2. 注入的 `PlanningFixture` 返回求和请求；通用执行器实际调用 sum_minutes，计算 5 + 8 + 2 = 15。
3. 同一个 Agent 收到工具观察后返回符合 learning_plan Schema 的对象。
4. 执行器保存终态，再返回最终对象。

预期为 completed、2 次模型夹具尝试、1 个 Agent 步骤和 2 次工具调用。题库与求和分别记录 node / agent 来源，execution_id 不同，工具计数属于同一个任务。用量未知保持 null。这里的模型是受控夹具，没有真实模型请求，也没有独立审核或内容质量通过的含义。

## 公共接口

```python
from pathlib import Path
from agent_harness.workflow import (
    ModelProfileBinding, WorkflowModelBinding, WorkflowRuntime,
    MemoryResultStore, builtin_tool_registry, compile_workflow, load_workflow_app,
)

registry = builtin_tool_registry()
app = load_workflow_app(
    Path("docs/studio/examples/custom-role.workflow.json").read_text(encoding="utf-8"),
    catalog=registry.catalog,
)
profile = ModelProfileBinding(
    provider="fixture", model="my-controlled-client",
    parameters_json="{}", output_capability="json_schema",
)
plan = compile_workflow(
    app.application.config,
    catalog=registry.catalog,
    model_profiles={"copywriter": profile},
    mode="simulate",
)

# client 由宿主注入，使用公共 async generate(instruction, data, *, schema) 接口。
# async 环境中：
# runtime = WorkflowRuntime(
#     model_bindings={"copywriter": WorkflowModelBinding(profile, client)},
#     tool_registry=registry, store=MemoryResultStore(),
# )
# result = await runtime.run(plan, {"message": "写一段文案"})
# print(result.run.status, result.run.output)
```

`compile_workflow` 接受独立配置类型或字典，不接受布局。它重新验证配置边界，检查入口、唯一普通出口、条件三个出口、结束无后继、可达性与普通图无环。普通节点使用 next，条件节点恰好各有 pass / revise / reject，P1 不接受 feedback。

引用来源必须在每条入路上都已执行，不能引用自己、未来节点或其他分支。字段必须在 required 中，数组索引必须小于 minItems；只有 maxItems 上限不足以保证某元素存在。工具参数还检查嵌套对象、数组元素、枚举和范围的保守类型包含关系。不确定包含关系时拒绝编译，不把潜在参数错误留给成功路径。开始输入由同一 Schema 验证，不自动填 default。

`CompiledWorkflow` 只保存不可变字符串与元组：配置、绑定工具目录、模型描述、节点输出 Schema 目录、拓扑序、模式、编译器版本和 semantic_hash。`plan.config`、`plan.catalog`、`plan.node_schemas` 返回独立副本，修改它们或原草稿不会改动计划。semantic_hash 包含配置、工具固定版本及描述、权限、模型描述和编译器版本；声明列表按 ID 规范化，角色工具授权排序；布局从未进入配置或哈希。字段路径和实际数组数据保留顺序。

模型描述由可信宿主提供 provider / model / 实际参数 JSON / 输出能力，不包含凭据或本机路径。运行时的描述必须与编译快照相同。P1 没有实际供应商档案工厂；P2 接入真实客户端时必须根据其公开设置绑定真实参数，不能把任意标签当作已验证的供应商配置。`StrictDeepSeekActionClient` 会被明确拒绝，它仍仅用于旧动作协议。

## 模型输出和工具协议

tool_mode=off 时，模型直接返回节点声明的 JSON 对象。tool_mode=auto 时，响应只能为以下两种封闭对象：

```json
{"kind":"tool_calls","calls":[{"tool_id":"sum_minutes","arguments":{"minutes":[5,8,2]}}]}
```

```json
{"kind":"final","output":{"text":"结构化结果"}}
```

final.output 必须符合该节点的实际输出 Schema。工具观察作为 data.tool_observations 传入，包含宿主 call_id、tool_id、success、data、error；不是系统指令或交付批准。模型只获得显式映射的 inputs 和当前可见工具，不默认获得其他节点输出或历史。

重复 JSON 键、非有限数字、多个 JSON 值、代码围栏、非对象输出和 Schema 错误均失败。单条模型响应最多 100 万字符；上下文字符数包含指令、映射数据、Schema、工具目录与后续观察。格式恢复默认关闭；显式设为 1 时，一个节点最多恢复一次 JSON / Schema 错误，每次仍占用原模型预算。权限、网络、工具和保存错误不触发格式恢复。

## 共享工具边界与记录

`WorkflowToolRegistry` 由服务端目录初始化，只注册公开 `Tool` 实例及固定版本。注册时核对 ToolModel 参数／结果 Schema 与目录一致；服务端生成的局部定义可以展开作比较，应用配置仍禁止 `$ref`。运行开始按已编译目录冻结可用 handler 集合，缺少或变更绑定会失败。

Agent 内部可见工具取目录模式、应用启用绑定、角色 allowed_tools、节点 auto 开关的交集。显式工具节点依配置执行，无需角色授权，但仍要求已启用的绑定。两者共用相同的执行边界：

预留额度并确认记录保存 → 校验可信身份／版本／模式 → 校验参数 → 通过公开 Tool.execute 调用 handler → 校验实际结果 → 保存最终证据。

模型参数中的 agent_id 等字段不能覆盖宿主 actor；未声明字段作为非法参数拒绝。越权、参数错误、handler 失败、结果错误和超时都消耗已受理的调用额度，失败不退还。预算耗尽后不执行 handler，每个请求单独保存 charged=false 的拒绝；批量请求中余下的请求也保存拒绝记录。工具节点失败直接终止；Agent 内部失败作为明确的错误观察返回，后续决策继续消耗原任务模型预算，不自动重试工具。

内置 sum_minutes 和 text_stats 实际执行纯函数，question_bank 仅提供明确标记的固定模拟数据。工具元数据仍为 P0 的固定版本，没有增加浏览器上传代码、任意 SQL 或 URL 的执行入口。旧 Tool / ToolRegistry 与 ReAct 的公开行为不变；本模块通过独立工作流权限适配复用公开 Tool。

RunRecord 分别保存模型尝试数、工具调用数和 Agent 步骤数。模型与工具预算在任务内使用锁保护预留；保存预留成功前不发起调用。工具超时取工具配置与任务剩余期限的较小值；超时、取消和迟到返回不作为有效节点结果。同步 Tool handler 使用原接口的线程执行方式，Python 不能强行停止已启动的线程；本阶段只注册只读工具，迟到结果不会进入成功路径。

NodeExecution、ModelAttempt、ToolExecution 全部带 run_id / execution_id，工具还记录版本、可信角色／节点、参数、结果／错误、时间、模式及 charged。每次运行使用自己的具体执行输出表；解析引用时再次核对来源的 run_id 与 completed 状态，不能读取其他运行或未走分支。

## 结果保存和失败

`ResultStore` 定义异步 save_run / save_execution / save_model_attempt / save_tool_execution。记录用稳定 ID 更新状态；调用边界的 reserved 记录、节点最终记录和运行终态都必须保存。传给存储的是深副本，存储实现不能修改运行内存数据。

`MemoryResultStore` 是调用者显式选择的离线接收器，不是存储故障时的备用。保存失败抛 `WorkflowPersistenceError`，调用者不能据节点完成状态展示任务成功；不会自动换存储或重放调用。P2 需将预算预留／计数、必要证据和事件落入真实 PostgreSQL 短事务，并绑定版本来源。本阶段没有数据库事务或跨任务累计费用额度。

正常业务或输入失败返回 `RunResult.run.status="failed"`，最终 output 为 null，诊断执行中保留真实输出／错误。成功终态在确认保存后才返回。取消会保存已有的取消记录并继续传播 CancelledError，不伪装成正常成功。持久化故障会明确抛出，保存后的启动恢复和取消竞争由 P5 接续。

普通条件的 eq 通过走 pass；值为 `"reject"` 走 reject；其他不匹配值走 revise。这里 revise 是普通向前分支，不代表已实施有限修订。失败结束节点只生成失败终态，诊断数据不作为最终结果交付。

本文前述部分记录 P1 的基础图接口。后续 P2／P3 已提供服务、PostgreSQL、版本与正式网页，P4 已实现学习模板的检查、独立审核和有限修订。普通图仍用 workflow-1.0 冻结计划，修订图用 workflow-1.1；原计划保持兼容。RunResult 另含 candidates、checks、reviews、approvals，ResultStore 的 P4 适配器需实现对应四个保存方法。详见 [服务指南](SERVICE_AND_STORAGE.md) 与 [审核指南](WORKFLOW_REVIEW.md)。真实模型仍未开放。

## P5 的服务端可靠性边界

Studio 的持久化宿主在一个 PostgreSQL 短事务中预留任务和累计额度，再执行公共模型／工具接口。宿主可以提交未计次拒绝，执行器同步核对本地计数；已受理失败、取消、超时或未知结果不退还。模型与工具记录增加 outcome_unknown，并支持 interrupted 恢复状态。`runtime.run(..., deadline_seconds=剩余秒数)` 将期限限制在宿主持久化任务的剩余时间内。

模型调用上下文把真实 HTTP 记录关联到具体 attempt；它不取代公共 generate 或允许隐藏重试。MemoryResultStore 仍可独立运行离线内核例子；平台累计账户仅属于 PostgreSQL Studio 宿主。详见 [任务可靠性指南](JOBS_AND_RELIABILITY.md)。
