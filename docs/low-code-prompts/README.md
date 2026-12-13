# Agent Harness 低代码改造开发 Prompt

这套 Prompt 用于让开发代理直接实施低代码改造。每次执行一阶段，完成实际代码、必要验证和阶段记录后报告结果。这里的 Prompt 是开发任务指令，不是业务 Agent 的提示词，也不是 AgentSpec。

先使用[通用约束](00-common.md)，再按顺序执行当前阶段。每份阶段 Prompt 都要求重新读取通用约束和已有状态，因此可以在同一聊天继续，也可以换聊天接续。任务内容来自[最终实现方案](../LOW_CODE_IMPLEMENTATION_PLAN.md)和[详细开发步骤](../LOW_CODE_DEVELOPMENT_STEPS.md)。

| 顺序 | 阶段 Prompt | 本阶段需要展示的成果 |
| --- | --- | --- |
| 01 | [契约与服务基础](01-contracts-and-service.md) | 服务可启动，原定义包可编译，错误可定位 |
| 02 | [配置与版本](02-applications-and-versions.md) | 网页创建应用、保存版本、单角色离线试聊 |
| 03 | [团队与审核](03-teams-and-delivery.md) | 关系图、多角色协作、错误候选阻断和合法修订交付 |
| 04 | [运行可靠性](04-jobs-and-recovery.md) | 重复提交保护、取消、刷新恢复、重启核对和预算约束 |
| 05 | [诊断与复用](05-diagnostics-and-exchange.md) | 真实运行详情、有限评测、配置导入导出和版本切换 |
| 06 | [安装与交付](06-packaging-and-delivery.md) | 源码目录外安装、主要操作路径、备份恢复和交付说明 |

当前阶段完成后，检查其实际成果和未解决问题，再发送下一阶段。不要把尚未执行的验证写成已通过，也不要仅完成方案描述而没有实现。

阶段结果统一写入 `docs/LOW_CODE_DEVELOPMENT_STATUS.md`。如果该文件尚不存在，由实际开始开发的代理创建；不覆盖旧 `IMPLEMENTATION_STATUS.md` 和历史真实模型报告。

仓库中的 `docs/vibe-coding` 是上一轮定义驱动 CLI 建设的提示词，保留作历史。本轮使用本目录，新增网页能力和合理测试投入按当前低代码方案与用户要求执行。

可以直接复制以下内容启动第一阶段：

```text
请在 /Users/wenxiaozhu/Desktop/实习项目/agent-harness 中工作。
先读取 docs/low-code-prompts/00-common.md 和 docs/low-code-prompts/01-contracts-and-service.md，再核对当前实现与已有阶段状态。
按照这两份文件直接实现并验证阶段一，只完成当前阶段。测试以关键路径和明确 bug 为重点，不追求 100% 通过。
完成后给出可验证成果、实际验证结果和已知限制，更新 docs/LOW_CODE_DEVELOPMENT_STATUS.md。
```

后续发送“读取通用约束和阶段二 Prompt，完成阶段二”，并替换为对应文件路径即可。用户明确指定继续其他阶段或连续执行时，以该次指令为准。

本目录交付的是可执行的开发指令，创建这些文件不表示对应阶段已经实现。
