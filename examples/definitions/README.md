# 数据定义包

- `health/team.json`：host、advisor、reviewer；日常习惯对话、建议与非强制审阅。
- `learning/team.json`：tutor、checker；学习目标、练习与协作反馈。
- `health-quality/team.json`、`learning-quality/team.json`：明确启用交付门的变体；独立审核、计算检查和有限修订后才输出最终回复。

各包含严格 Agent/Team JSON、外置 Prompt 和 `demo.json` 合成脚本。
角色、数量与协作边完全来自数据，普通框架不识别这些主题名称。
wheel 用户解压匹配的 `agent_harness-0.1.0.tar.gz` 即可取得本目录；无需安装源码或复制 src。
也可以将整个 health / learning 目录复制到任意位置，显式传入相应的 team.json 路径。

```sh
agent-harness validate --definition examples/definitions/health/team.json
agent-harness demo --definition examples/definitions/health/team.json
agent-harness validate --definition examples/definitions/learning/team.json
agent-harness demo --definition examples/definitions/learning/team.json --json
agent-harness demo --definition examples/definitions/learning-quality/team.json
agent-harness chat --definition examples/definitions/learning-quality/team.json --data-dir /path/to/data
```

demo 与默认 evaluate 无模型密钥、无供应商请求，明确标为脚本模拟；只能证明框架协议与约束。
实际模型只有 `evaluate --live` 显式启用，需要配置密钥，并受样本数和总调用上限约束。
完整格式、输出解释、在线命令和人工语义评价边界见 [实验说明](../../docs/EXPERIMENTS.md)。
