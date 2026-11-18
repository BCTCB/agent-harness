这套提示词用于把当前实现方案逐步交给编码助手执行。它们是实施任务，不是用于创建业务 Agent 的 AgentSpec 或系统 Prompt。编写日期：2026-11-18。

已固定的目标：用户在指定目录预写 AgentSpec/TeamSpec，定义包含 Prompt 和协作机制，启动时经校验由 Factory 创建 Agent，重点完成 CLI 多轮、多 Agent 对话。健康管理只是示例定义包。

建议每次只执行一步，验收完成后再发送下一步。同一聊天开始时先发送[总约束](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/00-common.md)；每个阶段文件也明确要求读取总约束，所以换聊天仍能恢复工作。执行者应读取项目里的文件，不能只根据聊天记忆猜测接口。

| 顺序 | 可直接交给编码助手的提示词 | 前置 |
| --- | --- | --- |
| 01 | [定义契约与回归基线](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/01-specs-and-baseline.md) | 无前置步骤 |
| 02 | [定义加载、引用校验与编译](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/02-loader-validation-compiler.md) | 步骤 01 |
| 03 | [Agent Factory、注册表与单角色调用](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/03-factory-registry-runner.md) | 步骤 02 |
| 04 | [上下文和单 Agent 多轮对话](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/04-context-single-agent-runtime.md) | 步骤 03 |
| 05 | [多 Agent 协作调度与共享预算](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/05-multi-agent-delegation.md) | 步骤 04 |
| 06 | [SQLite 会话存储与快照恢复](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/06-session-persistence.md) | 步骤 05 |
| 07 | [CLI 交互和单次调用](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/07-cli.md) | 步骤 06 |
| 08 | [事件、诊断与异常完善](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/08-events-errors-observability.md) | 步骤 07 |
| 09 | [示例定义包、离线演示和模型评测](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/09-definition-packs-evaluation.md) | 步骤 08 |
| 10 | [打包、独立安装和最终验收](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/10-packaging-final-acceptance.md) | 步骤 09 |

实际推进顺序为：定义契约 → 定义加载 → 实例创建 → 单角色对话 → 多角色协作 → 保存恢复 → CLI → 诊断 → 示例与评测 → 独立安装。不要把十步合成一次要求“一口气全部实现”的任务。

开始第一步可以直接发送：

```text
请读取 /Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/00-common.md 和 /Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/vibe-coding/01-specs-and-baseline.md，按照里面的要求完成第 01 步。直接实现并验证，只完成这一阶段。完成后报告实际结果，更新 IMPLEMENTATION_STATUS.md，等待我发送下一步。
```

后续把上述阶段文件替换成相应编号即可。跨聊天继续时，要求先读取 IMPLEMENTATION_STATUS.md 和当前代码；每步完成记录接口、定义变化与实际验证结果，降低上下文丢失造成的返工。

每个阶段以可验证的接口或功能结束。前几个阶段主要通过 Python 接口和测试验证；完整 CLI 在第 07 步交付。第 09 步提供可见的端到端离线演示，第 10 步做独立安装交付。不要在前几步把计划中的命令描述为已经可用。

本次只创建提示词文档，未执行其中的编码任务。完整设计见[实现方案](/Users/wenxiaozhu/Desktop/实习项目/agent-harness/docs/IMPLEMENTATION_PLAN.md)。
