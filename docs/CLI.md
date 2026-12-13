# 命令行对话

第 07 步实现 `agent-harness` 和 `python -m agent_harness.cli` 两个等价入口，使用标准库 argparse。
命令复用现有 Loader / Compiler、Factory、ConversationRuntime 和 SQLiteSessionStore，不另建调度逻辑。
旧库调用不依赖 CLI，没有增加运行依赖或领域运行逻辑；第 09 步的数据包与实验入口见[实验说明](EXPERIMENTS.md)。

## 安装和最小用法

安装 wheel 及完整依赖后使用命令入口：

```sh
python -m pip install /path/to/agent_harness-0.1.0-py3-none-any.whl
agent-harness --help
python -m agent_harness.cli --help
```

外部示例目录从匹配的 `agent_harness-0.1.0.tar.gz` 解压取得，包含 JSON、Prompt 和 demo.json；
源码开发才使用 `pip install -e .`。wheel 的实际独立安装、资源及测试见[发行验收](PACKAGING.md)。

下面的 team.json 指用户已有的定义文件，结构见[定义说明](DEFINITION_SPECS.md)。
不需要密钥的本地检查：

```sh
agent-harness validate --definition /path/to/team.json
agent-harness inspect --definition /path/to/team.json
agent-harness doctor --definition /path/to/team.json --json
```

validate、inspect 读取定义、校验结构和引用并编译，不创建模型客户端或数据库、不发模型请求。
inspect 显示入口、角色描述、允许协作边、模型档案名称、上下文和实际预算，不显示完整 Prompt。
doctor 额外检查所需供应商配置和数据目录是否可写，不打开数据库、不验证远端凭据或模型是否实际可用。
缺少配置的 doctor 返回退出码 4，检查结果仍包含在 JSON result 中。

真实运行沿用已有环境配置：

| 环境变量 | 用途 |
| --- | --- |
| `LLM_PROVIDER` | `gemini` 或 `deepseek`；省略或空白时沿用 gemini 默认值 |
| `GEMINI_API_KEY`、`GEMINI_MODEL` | Gemini 凭据与模型 ID |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL` | DeepSeek 凭据与模型 ID |

由宿主在环境中配置以上值后：

```sh
agent-harness run --definition /path/to/team.json --message "第一条消息" --json --data-dir /path/to/data
agent-harness chat --definition /path/to/team.json --data-dir /path/to/data
agent-harness chat --session SAVED_SESSION_ID --data-dir /path/to/data
agent-harness sessions list --data-dir /path/to/data --json
agent-harness sessions export SAVED_SESSION_ID --data-dir /path/to/data
agent-harness runs show SAVED_TURN_ID --data-dir /path/to/data
```

run 只进行一个用户轮次，内部仍可按定义多次委托；成功后关闭会话并保留快照、历史和诊断。
chat 创建或恢复一个会话连续使用；每条普通消息沿用同一 Registry，不重复初始化全团队。
恢复使用已保存的定义和 Prompt，原文件修改或删除不改变旧会话，也不自动重放模型请求。

## 模型档案映射

CLI 默认提供 `model_profile="default"`，供应商由 LLM_PROVIDER 选择。
定义中其他模型档案必须显式提供映射；同一个选项可以重复：

```sh
agent-harness validate --definition /path/to/team.json --profile lead=gemini --profile analysis=deepseek
agent-harness chat --definition /path/to/team.json --profile lead=gemini --profile analysis=deepseek --data-dir /path/to/data
agent-harness chat --session SAVED_SESSION_ID --profile lead=gemini --profile analysis=deepseek --data-dir /path/to/data
```

`--profile NAME=PROVIDER` 是 CLI 宿主配置，不修改定义 Schema。允许的供应商仅 gemini/deepseek，
名称非空且同一命令不重复声明；可以用 `--profile default=deepseek` 显式覆盖默认档案的供应商。
validate/inspect 只校验档案名称存在，不要求其密钥。真实运行和 /new 在创建会话前检查所需档案，
缺少密钥、无效模型 ID 或不支持的默认供应商明确报错，绝不自动使用模拟结果。
同一供应商的别名复用一个现有供应商客户端与连接池，各角色上下文仍由 Runtime 隔离。
恢复时需重新提供非默认映射及环境配置；快照只保留档案名称，不保存该映射、API Key 或客户端。

## 聊天命令和取消

| 输入 | 行为 |
| --- | --- |
| `/help` | 显示已支持命令 |
| `/agents` | 当前快照的角色、描述和允许接收方 |
| `/history` | 当前会话的 completed 用户/最终助手问答；不显示失败、取消或协作 trace |
| `/status` | 会话 ID、轮次数、最近状态和已记录模型调用次数 |
| `/new` | 创建独立新会话，成功后关闭上一个会话；不删除旧记录 |
| `/exit` 或输入结束 EOF | 关闭运行资源和数据库，保留已保存结果 |

由 --definition 启动时，/new 重新加载该定义路径；定义或必需模型配置检查失败会报告错误，
原会话仍可继续。由 --session 恢复时，/new 使用旧会话自己的完整快照，不依赖原文件。
新会话使用新的角色实例与空历史。未知斜杠命令报告提示，不作为普通任务调用模型。

Ctrl-C 在模型运行期间只取消当前 respond，等待 Runtime 保存 cancelled 后继续输入。
取消及失败内容不会进入成功历史；不会把中间协作者正文当作最终回复。
Ctrl-C 在等待输入时取消本次输入等待，不新建轮次、不退出聊天。
单次 run 被 Ctrl-C 取消时返回退出码 130，并在请求已开始时保存 cancelled。
EOF 和 /exit 正常退出为 0；交互中的单轮失败会显示错误并继续，之后正常退出仍为 0。

输入由一个按需读取的 daemon 线程接收，SQLite、Runtime 和模型操作仍留在主事件循环线程。
阻塞的标准输入不会阻止取消或进程退出，正常输入线程在退出时停止。
该线程没有业务任务、调度或持久化工作；没有使用 Python 3.11 专属的 Runner、TaskGroup 或取消计数接口。

## 输出和退出码

正常 run/chat 仅将入口最终回复写入 stdout；进度、会话/轮次 ID、提示符和错误说明写 stderr。
/help、/agents、/status 等交互诊断也写 stderr，显式请求的 /history 问答写 stdout。
不显示动作 JSON、协作者中间正文、未完成输出或私有推理。
sessions export / runs show 是用户显式请求的完整诊断，默认输出一个 JSON envelope；
参数解析成功后，这两个命令的运行错误也使用同样的 JSON envelope。
导出包含定义、Prompt 和对话文本，但不包含注入的凭据或客户端。

`--json` 可在总命令前、分组后或叶子命令后设置，所有 JSON 结果都使用 `output_version="1"`：

```json
{"output_version":"1","ok":true,"command":"run","result":{"session_id":"...","turn_id":"...","status":"completed","reply":"..."}}
```

示例省略了实际 TurnResult 的时间、错误字段和调用次数。错误格式：

```json
{"output_version":"1","ok":false,"command":"run","error":{"code":"not_configured","message":"Model configuration is incomplete; run doctor for local checks."}}
```

定义错误的 error.details 包含文件、字段和固定说明；存储错误只给允许的安全原因码。
模型已运行但未完成时，失败 run 的 result 包含安全 TurnResult，reply=null；
doctor 未就绪时 result 包含本地检查结果。参数解析失败时 command 可以为 null。
每次非交互 JSON 命令只有一个完整对象，没有进度前缀；错误进度与其他诊断不会混入 stdout。
参数解析错误采用固定文案，不回显可能含凭据的未知参数值，模型和内部异常也不打印原始详情。

交互 chat 不接受 --json，返回参数错误 2；需要机器读取单轮结果时用 run --json。
--help 和 --version 是纯文本的显示操作，不创建资源。

| 退出码 | 含义 |
| --- | --- |
| `0` | 命令完成；或聊天由 /exit、EOF 正常结束 |
| `2` | 参数错误、不支持的命令/选项或无效档案映射 |
| `3` | 定义结构或跨文件引用错误 |
| `4` | 必需模型配置缺失、Agent 初始化失败，或 doctor 本地检查未就绪 |
| `5` | 轮次失败、存储/输入输出/资源清理或其他运行错误 |
| `130` | 单次调用或整个命令被取消；聊天仅取消某一轮时继续运行 |

## 存储和嵌入测试

`--data-dir` 可以放在命令前或后，目录中使用 `conversations.sqlite3`。
默认目录为 `~/.local/share/agent-harness`；需要写入时创建目录。
空的 sessions list、读取缺失记录、validate/inspect/doctor 都不会创建该目录或数据库。
同一个数据文件同时只能由一个 store 管理，另一个命令遇到活跃文件锁会明确返回存储错误，
不会把正在执行的轮次当作遗留运行。完整事务/快照规则见[持久化说明](SESSION_PERSISTENCE.md)。

CLI 为受控 stdin 和确定性离线测试提供以下 Python 入口：

```python
from agent_harness.cli.commands import async_main, main

main(argv=None, *, stdin=None, stdout=None, stderr=None,
     runtime_services: RuntimeServices | None = None) -> int
await async_main(argv=None, *, stdin=None, stdout=None, stderr=None,
                 runtime_services: RuntimeServices | None = None) -> int
```

runtime_services 必须由调用者显式注入，不与 --profile 混用；普通终端命令没有隐式离线模式。
嵌入现有事件循环使用 async_main；main 为同步进程入口。注入的共享客户端由宿主关闭，
Factory 创建的角色自有资源按既有契约释放。离线测试使用临时目录和 mock 客户端/HTTP 传输，
不能作为真实供应商响应质量、远端 Schema 支持或真实凭据有效性的证据。

第 08 步已增加 `--events`：将不含正文的生命周期 JSON 行写入 stderr，stdout/JSON 结果保持原契约。
错误结果增加 error_agent_id / error_call_id，文本也显示可用的失败角色与调用 ID。
Langfuse 默认只采集元数据，正文采集需独立显式开启；详见[事件与追踪说明](EVENTS_AND_OBSERVABILITY.md)。
第 09 步已增加 [demo / evaluate 与两个数据定义包](EXPERIMENTS.md)。
这两个命令默认使用脚本和独立内存会话；只有 evaluate --live 才使用真实模型，只有显式 --data-dir 才写入合成会话。

## 2026-11-20 补充：失败恢复与独立验收

chat 增加 `/retry`，明确重发最近一次未完成请求；`/replace 完整请求及条件` 用于重述。
恢复失败/取消/中断的会话时显示相同提示。原有直接输入新请求的行为保留，
但会提示未完成请求的条件不在成功历史中；不会自动重试或将失败助手输出写入成功历史。

独立模块 `python -I -m agent_harness.cli.acceptance_report prepare/check` 提供离线策略准备与判定，
`python -I -m agent_harness.cli.live_acceptance --policy PATH` 在发送请求前绑定完整固定策略。
用法与预算、质量和覆盖规则见[正式演示验收](DEMO_ACCEPTANCE.md)。

## DeepSeek 严格动作输出（2026-11-22，显式选择）

定义驱动 chat / run / evaluate --live 可设置：

```sh
export AGENT_HARNESS_DEEPSEEK_ACTION_OUTPUT=strict_tools
```

配合原有 DEEPSEEK_API_KEY / DEEPSEEK_MODEL 和 LLM_PROVIDER=deepseek 使用。
该选项仅改变新对话模式的供应商输出通道；默认 json_object 保留。
严格模式使用 DeepSeek 官方 beta 端点返回受约束的 reply/delegate 值，仍由本地 Runtime 校验并调度，
没有新增业务工具或答案修补。此模式单独使用的完整在线复测未通过。

## 显式有界协议恢复

交付前内容审核使用 `examples/definitions/health-quality/team.json` 或 `learning-quality/team.json`。
`inspect` 会显示 delivery 配置；普通包保持兼容。启用审核会产生独立计数的模型请求，
只有获准文本才显示给用户，失败可用 `/retry`，原宿主检查会保留。
详见[交付门](DEMO_ACCEPTANCE.md)。

```sh
export AGENT_HARNESS_PROTOCOL_RETRIES=3
```

该设置用于定义驱动 chat/run/evaluate --live，默认 0，范围 0–3。
它只重试尚未执行的 JSON/动作结构拒绝，每次尝试都消耗原调用预算和真实请求额度；
权限、网络、HTTP、超时与存储错误不重试，已经完成的委托不重放。
成功前的失败调用仍保存在 runs show / session export 中。
策略 prepare 和独立在线验收使用 `--protocol-retries 3`，整批可额外设置 `--max-batch-calls N --fail-fast`。
无需启用严格通道；新的固定复验使用原 JSON 通道和独立恢复策略。
2026-11-22该固定复验已通过：16段、24轮全部完成，34次真实调用，本批没有触发重试。
恢复边界由13项离线测试验证；完整离线回归546项通过。整体内容质量验收仍独立待评估。
