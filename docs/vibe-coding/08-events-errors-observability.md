执行阶段 08：事件、诊断与异常完善。

工作目录：/Users/wenxiaozhu/Desktop/实习项目/agent-harness
前置条件：步骤 07已完成并通过相应验证。

先完整阅读并遵守 /Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/00-common.md，再阅读实现方案及当前阶段状态记录。本次只完成本阶段，不自动进入下一阶段。

目标：能够解释 Agent 如何创建和协作，并确保诊断不会改变对话正确性。

接入统一通用事件：
definition_loaded、agent_created、agent_disposed、turn_started、agent_started、agent_delegated、agent_replied、turn_completed、turn_failed、turn_cancelled。

事件带 schema/定义版本、session_id、turn_id、agent_id、instance_id、call_id、parent_call_id、耗时、状态与安全错误代码。显示 Prompt 哈希和来源，不默认打印完整 Prompt、任务和对话；实际 usage 可获取时记录，否则为空，不伪造计费用量。

普通元数据事件与用户明确保留的会话内容分开。为协作消息提供显式诊断开关或查询入口，不能展示模型私有思维链。

检查现有 observability 中完整 payload 进入追踪的路径，新增明确内容采集开关与统一过滤。默认发送元数据；开启 Langfuse 不自动意味着上传全部对话。兼容原有 trace 层级和调用关联，使用当前测试证明，不删除旧追踪测试来回避问题。

区分可选事件消费者失败和必要会话持久化失败：前者不改变业务结果，后者不得伪装为已经可靠保存。错误信息应能定位定义字段或失败角色，同时不暴露凭据和底层敏感响应。

验收：
- 多角色调用树与事件关联正确，失败和取消也有终止事件。
- 两个并发会话不会共享事件上下文。
- 故障事件消费者及追踪服务不影响正常回复。
- 默认内容过滤覆盖 Prompt、协作文本和凭据。
- 原有审核预设继续只交付批准内容，新模式不因角色叫 reviewer 就虚报已通过审核。
- 运行完整回归，记录兼容性结果。

交付时按总约束报告实际变更、使用方法、测试结果，并追加阶段状态记录。
