执行阶段 01：定义契约与回归基线。

工作目录：/Users/wenxiaozhu/Desktop/实习项目/agent-harness
前置条件：无前置步骤。

先完整阅读并遵守 /Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/00-common.md，再阅读实现方案及当前阶段状态记录。本次只完成本阶段，不自动进入下一阶段。

目标：建立 AgentSpec、TeamSpec 的唯一类型契约及 JSON Schema，保留现有项目行为。

先核对当前安装、测试和版本管理状态，运行一次完整离线回归，记录实际基线。读取现有 Pydantic 使用方式，避免为此改变整个项目。

在 agent_harness.conversation.specs 中实现严格且版本化的定义，保持计划中的字段：
- AgentSpec：schema_version、id、description、prompt、model_profile、context、collaboration。
- prompt 仅允许 text 或 file 中的一项，字段类型严格、内容非空，禁止未知字段。
- context.history 首版仅 none/user_visible，max_chars 为正整数。
- collaboration.allowed_recipients 为不重复的合法角色 ID。
- TeamSpec：schema_version、id、agents_dir、entry_agent、collaboration、runtime。
- collaboration.mode 仅 delegation，max_depth 定义为入口深度 0、每次委托加 1。
- runtime 包含 max_model_calls_per_turn 和 timeout_seconds，正数且拒绝非有限数字。
- 明确 ID 字符规则、默认值和 schema_version="1"。默认值写入文档和 Schema，不依赖样例猜测。

以类型模型为唯一来源导出 agent.schema.json、team.schema.json，提供可复现的导出方式，不手工维护一套不同字段的 Schema。模型凭据不属于这些类型。解析后的运行 Spec 与用户原始 Spec 分开，提前定义最小的数据边界，暂不实现文件加载和模型调用。

验收：
- 内联 Prompt 与文件引用两类定义能解析。
- 双选/未选 Prompt、未知字段、非法版本、错误类型、重复接收方、无效预算与协作模式被拒绝。
- 导出 Schema 与当前类型模型一致。
- 旧测试与两个离线示例仍可运行。
- 本阶段只有声明式通用契约，不出现健康或固定角色判断。

交付时按总约束报告实际变更、使用方法、测试结果，并追加阶段状态记录。
