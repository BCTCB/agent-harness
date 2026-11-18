执行阶段 03：Agent Factory、注册表与单角色调用。

工作目录：/Users/wenxiaozhu/Desktop/实习项目/agent-harness
前置条件：步骤 02已完成并通过相应验证。

先完整阅读并遵守 /Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/00-common.md，再阅读实现方案及当前阶段状态记录。本次只完成本阶段，不自动进入下一阶段。

目标：让 Factory 从解析后的定义创建统一 AgentRunner，并通过注入模型完成一次合法动作生成。

实现 factory、registry、agent、messages：
- Factory.create 接收 ResolvedAgentSpec 和运行服务，生成稳定 agent_id 与独立 instance_id。
- 不按角色名写不同类，不在创建阶段调用模型。
- Registry 按会话隔离，支持查找、重复注册检查和关闭。
- 模型客户端可共享，但上下文和当前调用状态不能保存在共享可变容器里。
- 明确资源所有权：Factory 不擅自关闭宿主注入的共享客户端；自有资源在失败或关闭时释放一次。

AgentRunner 只负责一次模型调用和动作解析，暂不负责递归调度。输入包含角色 Prompt、当前任务、显式协作消息、允许接收方目录与预算信息。框架加入最小通信协议，不加入领域规则。

支持两类动作：
{"action":"delegate","recipient":"some_id","content":"协作请求"}
{"action":"reply","content":"回复内容"}

保持动作模型、传给供应商的响应 Schema 和解析器一致。delegate 必须有接收方，reply 不得夹带有效接收方；content 必须非空。无效 JSON、未知动作、多余字段、重复字段和不一致载荷失败，不能用正则截取或默认值伪造成功。具体接收方权限仍须由后续 Runtime 再次校验。

复用 LLMClient 与现有供应商；新对话动作和旧 ReAct 动作分开，原有接口不变。

验收：
- 不同定义生成不同实例，Prompt 精确注入对应调用。
- 相同模型服务创建的两个角色不共享对话内容。
- 纯创建阶段无模型调用。
- 模型模拟返回的 reply/delegate 正确解析，坏载荷不进入调度。
- 覆盖初始化失败清理、重复注册、关闭与共享客户端所有权。

交付时按总约束报告实际变更、使用方法、测试结果，并追加阶段状态记录。
