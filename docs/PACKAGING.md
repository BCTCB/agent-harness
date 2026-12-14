# 打包、独立安装与扩展

发行名称为 agent-harness，导入名称为 agent_harness；版本保持 0.1.0，Python 要求为 3.10+。
AgentSpec / TeamSpec、快照/导出和实验的格式版本仍为字符串 "1"，SQLite user_version 仍为整数 1，未增加运行依赖。

## 两类发行物

| 发行物 | 内容 |
| --- | --- |
| `agent_harness-0.1.0-py3-none-any.whl` | 全部运行模块、两个 CLI 入口、六份包内 JSON Schema、Studio SQL／正式模板／页面资源、发行元数据 |
| `agent_harness-0.1.0.tar.gz` | 上述源码及 Schema、tests/fixtures、旧 minimal/offline_demo、health/learning 定义与 Prompt/demo.json、全部 Markdown 文档、验收脚本 |

Schema 以 Pydantic 类型为唯一来源。源码根 schemas/ 供编辑器使用，
包内 agent_harness/conversation/schemas/ 供已安装环境读取，两处都由相同导出器生成。
修改类型后更新两处生成文件，并执行：

```sh
python -I -m agent_harness.conversation.definitions.export_schemas --output schemas --check
python -I -m agent_harness.conversation.definitions.export_schemas --check-packaged
```

包资源可通过标准库 importlib.resources 读取；校验命令不会写入安装目录。
具体字段、默认值、导出函数签名见 [DEFINITION_SPECS.md](DEFINITION_SPECS.md)。

## 构建与验收

先在开发环境安装本项目和构建工具；依赖从可用索引或完整本地 wheelhouse 获取：

```sh
python -m pip install . build 'setuptools>=68' wheel
LANGFUSE_TRACING_ENABLED=false python -W error::ResourceWarning -I -m unittest discover -s tests -q
python -m pip check
python scripts/build_studio_web.py --check
python -m build --no-isolation --outdir dist
python scripts/verify_distribution.py --wheel dist/agent_harness-0.1.0-py3-none-any.whl --sdist dist/agent_harness-0.1.0.tar.gz --work-dir /tmp/agent-harness-acceptance-new
```

默认 build 先构建 sdist，再从其内容构建 wheel，避免只在工作区才完整。
验收目录必须尚不存在，并位于源码目录之外。如果下载依赖不可用，加入
`--wheelhouse /absolute/path/to/wheels`，脚本按 --no-index 完整解析依赖，不使用 --no-deps。
本地 wheelhouse 必须包含当前 Python/平台可用的全部传递依赖。
构建前已安装 setuptools/wheel，故可使用 --no-isolation；全新运行环境始终由脚本另行创建。

脚本只使用标准库，执行以下实际检查，任何命令失败即停止并保留日志：

1. 检查源码包的测试、夹具、文档和两个定义包，核对 wheel 与 sdist 的每个运行模块和 Schema。
2. 从源码包仅复制 tests/examples/schemas/docs/scripts 与说明文件；不复制 src，不设置 PYTHONPATH。
3. 创建无系统包继承的新 venv，按完整依赖安装 wheel，用 -I 确认导入来自该环境。
4. 每个已安装模块和 Schema 与 wheel 逐字节比较，同时检查 RECORD SHA-256 和 CLI entry point。
5. 执行完整离线测试、pip check、两个旧示例、公开及包内 Schema 校验、两种 CLI 入口的帮助。
6. 对两个定义包分别执行 validate、inspect、demo、evaluate。
7. 以显式注入的确定性模型通过 CLI run 保存会话；删除外部定义和 Prompt 目录，
   另启进程经 CLI chat --session 恢复并继续，确认历史、快照、保存轮次及关闭状态。
   再执行 sessions list/export 和 runs show。这是离线持久化验证，不代表在线模型调用。

结果在验收目录 report.json，含实际命令、退出码、耗时、依赖版本、导入路径、文件清单、
两个发行物的 SHA-256；logs/ 保留 stdout/stderr。最终实际结果见 [TEST_REPORT.md](../TEST_REPORT.md)。
本地 .verification/ 保存当前阶段的工作区日志及独立报告副本，不属于运行资源。

## wheel 用户获取示例

同时取得匹配版本的 wheel 和源码包。安装 wheel 后，解压源码包即可取得
examples/definitions/health、learning 以及旧 Python 示例；不需要安装源码包。
例如在解压后的目录执行：

```sh
agent-harness validate --definition examples/definitions/health/team.json
agent-harness demo --definition examples/definitions/health/team.json
agent-harness demo --definition examples/definitions/learning/team.json --json
```

也可以复制整个定义包到任意目录，然后用绝对或相对路径显式传入 --definition。
Prompt 的 file 引用相对各自 *.agent.json 定位，samples 默认使用 team.json 旁的 demo.json。
demo 不依赖 wheel 中的领域资源，也不向源码树回找目录。

## 增加角色、修改边、切换场景

- 在 agents/ 添加独立的 NAME.agent.json，声明唯一合法 id、description、prompt 和 model_profile。
  file Prompt 引用外部 Markdown；模型档案名必须由宿主配置，API Key 只存在于环境或注入服务。
- 修改调用方的 collaboration.allowed_recipients 来增加或删除边；仅在 Prompt 中提到角色不会授予权限。
  按需修改 team.entry_agent、max_depth、每轮调用数和期限。入口深度为 0，所有委托共享轮次预算。
- 同步更新 demo.json 的角色、路由和脚本，先 validate，再 demo；修改后的定义仅对新会话生效。
  恢复旧会话仍使用已保存的完整 Prompt 和权限快照。
- 切换主题只需替换定义包和样本，无须领域 Python 类。当前支持串行 delegation 及 delegate/reply；
  reviewer/checker 只是定义的角色名，强制审核仍属于原 AgentPair API。

## 实际限制

实际验证平台和解释器见最终报告；Python 3.10 语法检查不能代替在 3.10 上执行完整测试。
源码内和源码外测试均为确定性模型、模拟 HTTP/SSE、内存追踪与临时数据库，不检验真实领域判断质量。
在线 evaluate --live 必须显式启用且具备有效供应商配置，绝不自动回退离线脚本。
没有在线模型、远端 Langfuse、Windows 终端的实际验收结论。
SQLite 单个文件同一时刻由一个 store 管理，不提供并行委托、业务操作、Web 服务或后台调度。

## Studio P2 可选服务资源

P2 增加独立 `agent-harness-studio` 命令与包内 `studio/migrations/*.sql`，原 `agent-harness` 入口不变。
安装可选 `.[studio]` 才会增加 FastAPI、Uvicorn、Psycopg 及连接池；核心依赖没有数据库或网页框架。
源码包还包含 deploy 的 Compose 与占位环境文件。服务启动与真实数据库检查见 [Studio 服务指南](studio/SERVICE_AND_STORAGE.md)。

发行验证脚本将 SQL 纳入 wheel／源码资源比对，并安装 studio extra 来运行当前完整测试。
没有独立 PostgreSQL 测试库变量时，服务集成检查会明确跳过，脚本记录 skipped_tests，不将跳过视为数据库验收。
