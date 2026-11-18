执行阶段 07：CLI 交互和单次调用。

工作目录：/Users/wenxiaozhu/Desktop/实习项目/agent-harness
前置条件：步骤 06已完成并通过相应验证。

先完整阅读并遵守 /Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/00-common.md，再阅读实现方案及当前阶段状态记录。本次只完成本阶段，不自动进入下一阶段。

目标：提供真正可使用的终端入口，并把所有命令接到已有服务，不再另写一份运行逻辑。

使用标准库 argparse，注册 agent-harness 命令，并支持 python -m agent_harness.cli。实现：
- validate --definition <team.json>：结构与引用校验，零模型请求。
- inspect --definition <team.json>：入口、角色、协作图、模型档案和实际设置。
- chat --definition <team.json>：新会话连续对话。
- chat --session <id>：从存储恢复。
- run --definition <team.json> --message <text> --json：单轮调用。
- sessions list / sessions export <id>。
- runs show <turn_id>。
- doctor --definition <team.json>：检查本地配置和凭据是否存在，不打印值，默认不发模型请求。

必要时提供统一 --data-dir 参数。真实模式使用现有供应商和环境配置；缺少密钥应明确提示，不能自动用模拟结果代替。

交互命令至少 /help、/agents、/history、/status、/new、/exit。Ctrl-C 取消当前轮次后能继续输入，退出关闭自有资源并保存已有结果。避免为每条用户消息重复创建全团队或丢失会话。

stdout 输出最终文本或一个完整 JSON 结果；进度和诊断去 stderr。默认不打印动作 JSON、协作者中间输出或未审核草稿。JSON 错误输出与退出码有稳定契约。

验收：
- 通过子进程或受控 stdin 完成交互和单次调用测试，不依赖人工输入。
- 无密钥能 validate/inspect 并运行显式离线测试。
- 命令参数错误、定义错误、运行错误与正常退出可区分。
- 已有库调用不依赖 CLI。
- 更新当前已实现命令的最小用法，不宣传尚未实现的入口。

交付时按总约束报告实际变更、使用方法、测试结果，并追加阶段状态记录。
