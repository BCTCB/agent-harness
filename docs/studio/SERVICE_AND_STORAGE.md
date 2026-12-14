# Studio 本地服务与 PostgreSQL（P2）

P2 将 P1 的真实工作流执行器接入 HTTP 和 PostgreSQL。应用、带编辑号的草稿、独立布局、不可变版本／预览、任务、调用预算、节点与工具证据都写入平台数据库。当前服务提供模拟模式；P3 已通过同源正式网页接入，P4 已接入检查、独立审核、有限修订和精确批准，P5 已补齐取消确认、重试、累计额度、SSE 和实际档案预检，详见 [任务可靠性指南](JOBS_AND_RELIABILITY.md)。真实模式默认停止。

## 启动

需要 Python >=3.10 和 PostgreSQL 17。P0 锁定的 PostgreSQL 17.12 已用于本轮实际验证；本机其他 PostgreSQL 主版本会被明确拒绝，不使用 SQLite 替代。

```sh
python -m pip install -e '.[studio]'
```

可用 Docker Compose 启动独立平台数据库（本轮验证使用源码构建的 PostgreSQL 17.12，没有运行 Docker）：

```sh
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env，将密码占位符及 URL 中的密码替换为同一个本地密码。
docker compose --env-file deploy/.env -f deploy/compose.yaml up -d
```

数据库为 agent_harness_studio，业务表位于 studio Schema。服务只从环境读取连接 URL，不读取浏览器或应用配置中的凭据。

```sh
set -a
source deploy/.env
set +a

# 明确执行迁移，不在普通启动或 API 请求中自动建表。
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
```

安装包也提供 `agent-harness-studio migrate` / `agent-harness-studio serve`；原 `agent-harness` 命令不变。服务绑定 127.0.0.1，固定单 worker。打开 [API 文档](http://127.0.0.1:8321/docs)，健康检查为 `/api/v1/health`。同源根路径 [工作台](http://127.0.0.1:8321/) 已提供正式画布，使用说明见 [正式前端指南](../../studio-web/README.md)；原 studio-demo 仍独立运行。

另开终端运行实际 HTTP 示例：

```sh
python examples/studio_api_demo.py
```

它创建工具节点应用、保存 v1、以版本来源提交 simulate 任务、查询终态和两类工具证据。预期 completed，题库节点与 Agent 内求和共消耗 2 次工具额度，实际合计 15。模型为明确的服务端夹具，question_bank 是固定模拟数据，无真实模型请求或内容质量审核。

## 已实现 API

统一前缀 `/api/v1`。完整字段见运行服务的 `/openapi.json`，配置仍使用 P0 同一套类型与解析入口。

| 路径 | 操作 |
| --- | --- |
| `GET /health` | 检查 PostgreSQL 连接、实际版本与调度器归属 |
| `GET /templates` | 服务端正式 v1 模板；完整学习模板默认使用 learning_revise_v1 |
| `GET /capabilities`、`/schemas`、`/model-profiles`、`/tools` | 支持范围、正式 Schema、脱敏档案和固定版本工具目录 |
| `GET/POST /applications`、`GET/PATCH/DELETE /applications/{id}` | 应用列表含节点／运行／当前版本摘要，新建、详情、名称／说明修改、逻辑删除；在途任务时拒绝删除 |
| `POST /applications/{id}/copy` | 复制当前草稿为新应用，不复制版本或历史任务 |
| `GET/PUT /applications/{id}/draft` | 请求包含 edit_version 和 config，冲突返回 409 |
| `GET/PUT /applications/{id}/layout` | editor_layout 与其自己的 edit_version；不改变草稿语义编辑号 |
| `POST /applications/{id}/validate` | 调用 P1 编译器，不调用模型 |
| `GET/POST /applications/{id}/revisions` | 冻结配置、布局、编译计划、模型／工具描述、哈希和说明 |
| `GET /applications/{id}/revisions/{revision_id}` | 查看不可变版本 |
| `PUT /applications/{id}/current-revision` | 选择属于本应用的版本，不更改草稿 |
| `POST /applications/{id}/draft/restore` | revision_id + 当前 edit_version；复制版本为新草稿，不改旧版本 |
| `POST /runs` | Idempotency-Key、application_id、明确来源、模式、fixture_id 与 inputs |
| `GET /runs`、`GET /runs/{id}` | 已提交状态与已确认的最终输出 |
| `GET /runs/{id}/executions`、`/model-attempts`、`/tool-executions` | 实际节点、模型和工具证据 |
| `GET /runs/{id}/candidates`、`/checks`、`/reviews`、`/approvals` | P4 候选、程序检查、实际审核与不可变批准；见 [审核指南](WORKFLOW_REVIEW.md) |
| `GET /runs/{id}/snapshot` | 本任务绑定的版本／预览配置与计划 |
| `GET /runs/{id}/events?after=0` | 按任务单调序号查询已提交事件；P5 支持 Accept:text/event-stream、Last-Event-ID 重连；不带 Accept 保留 JSON 查询 |

创建应用的请求为正式交换文件中的 application 对象，即 name、description、config、editor_layout。当前服务端模拟模型档案 ID 为 `default`；自定义角色可以使用它。P1 的 custom-role 示例使用 copywriter 作为注入档案示例，通过 HTTP 创建时需要显式将其 model_profile 设为 default，或由后续宿主注册该档案。

保存版本请求例如 `{"edit_version":1,"notes":"v1"}`。草稿版本号独立于正式版本编号，布局编辑也不会改变执行哈希。版本与预览表通过数据库触发器禁止 UPDATE / DELETE。

提交例子：

```http
POST /api/v1/runs
Idempotency-Key: my-first-run
Content-Type: application/json
```

```json
{
  "application_id": "服务端返回的应用 UUID",
  "source": {"kind":"draft","edit_version":1},
  "mode": "simulate",
  "fixture_id": "schema_v1",
  "inputs": {"message":"写一段文案"}
}
```

版本来源改用 `{"kind":"revision","revision_id":"服务端版本 UUID"}`。API 不接受浏览器替换快照、计划、工具 handler、权限余额或审核凭据。基础夹具为 schema_v1、tools_learning_v1、invalid_json_v1；另有 slow_schema_v1 和四条 learning_*_v1 路径，完整目录见 capabilities。配置或夹具不匹配时保留真实失败，不自动换模式。

同键同请求直接返回原任务，包括草稿随后已经变化的情况；同键不同请求返回 409。数据库的 UNIQUE(application_id,idempotency_key) 与 ON CONFLICT 负责最终约束，P5 的 admission_state 数据库行锁串行核对幂等与容量。默认最多 2 个活跃任务，容量不足返回 429，没有长期排队。

错误包含 code、message、node_id、edge_id、field_path、retryable。配置和输入错误 422，编辑／幂等冲突 409，容量不足 429，数据库或调度器不可用 503。普通错误响应不包含连接 URL、SQL 或原始驱动诊断。

## 存储和生命周期

使用 Psycopg 3 AsyncConnectionPool，每次短事务借还连接；handler 和模型执行期间不持有业务事务。JSONB 保存配置和证据，UUID、状态、时间、计数和来源保留独立字段与外键／CHECK／唯一约束。JSONB 行的文本形式不用于内容哈希，编译器使用应用层规范化 JSON。

迁移 SQL 作为 Python 包资源随 wheel 安装。`migrate` 在事务 advisory lock 下比较版本与 SHA-256 校验和；缺失版本仅通过显式命令执行，已执行文件变化或未知版本会拒绝继续，不覆盖校验记录。服务启动只核对，不自动迁移或修复。

调度器使用专用 PostgreSQL 会话连接持有同一数据库内 studio Schema 的固定 advisory lock；它不会回到连接池。取得归属后才能将遗留 accepted / running 标记 interrupted，不恢复调用栈、不补发模型或工具。第二实例未获锁时在恢复前失败。丢失锁连接后停止受理并取消当前任务；调用预留前再次检查归属，不自动重建锁。

原子边界包括：来源冻结 + accepted 任务 + 事件；任务行与累计账户行锁定 + 两种额度预留 + 调用记录 + 事件；节点／任务终态 + 必要事件。事件序号由任务计数行在同一事务分配，不使用全局序列冒充提交顺序。保存失败不会返回完成，也不会切到内存或 SQLite。

工具记录关联 run_id、execution_id、可信 node_id / role_id、固定工具版本、参数、结果／错误、模式和 charged。工具节点与内部循环共享数据库工具计数；已受理失败不退还，超额只记录未执行的拒绝。运行输出必须与已保存的成功结束节点一致。P4 已支持精确候选批准和最终提交复核；见 [审核指南](WORKFLOW_REVIEW.md)。

P5 的模型档案生命周期管理带记录的共享 httpx 传输与实际供应商客户端。真实模式要求额外的服务端明确授权、持久化累计额度与实际档案／工具预检；即使服务器有密钥，也不会自动发起真实模型请求。模型密钥不进入 API、导出配置、快照或任务记录。

Host 仅允许本机地址，带 Origin 的请求必须同源；写请求限制 2 MiB。这仍是本地单用户服务，没有账号、多租户或公网部署能力。

## 验证与版本

本轮实际组合：PostgreSQL 17.12、psycopg 3.3.10、psycopg-pool 3.3.4、FastAPI 0.162.5、Uvicorn 0.54.0、Starlette 1.7.0，运行于 Python 3.13.1。服务依赖均声明支持 Python >=3.10；实际 3.10 解释器未运行，不能视为已完成该版本运行验收。

基础测试不要求数据库。真实集成检查需要安装 studio 依赖，并设置指向**独立 PostgreSQL 17 测试库**的变量：

```sh
export AGENT_HARNESS_STUDIO_TEST_DATABASE_URL='postgresql://测试用户:测试密码@127.0.0.1:5432/独立测试库'
LANGFUSE_TRACING_ENABLED=false python -m unittest discover -s tests -p test_studio_service.py
```

测试会创建持久化样例、制造事务和迁移校验故障，并在 finally 中清理故障注入；不要指向日常平台库。没有该变量时数据库测试明确跳过，不能以跳过结果宣称数据库验收。SQL／JSONB／锁／HTTP 在本轮使用真实 PostgreSQL 验证，没有 SQLite 替代。

设计依据：[PostgreSQL 锁语义](https://www.postgresql.org/docs/17/explicit-locking.html)、[Psycopg 异步接口](https://www.psycopg.org/psycopg3/docs/advanced/async.html)、[Psycopg 连接池](https://www.psycopg.org/psycopg3/docs/advanced/pool.html)。实际检查与阶段限制见 [实施记录](IMPLEMENTATION_STATUS.md)。

P4 升级增加 `002_review.sql`，旧 worker 需停止后明确执行 migrate；原迁移校验和和 P3 普通图计划不变。完整学习模板及四条受控路径见 [工作流审核指南](WORKFLOW_REVIEW.md)。

P5 升级新增 `003_reliability.sql`，沿用同一平台数据库。新增 `/budget-accounts`、`/budget-accounts/{id}/limit`、`/budget-accounts/{id}/changes`、`/applications/{id}/preflight`、`/runs/{id}/cancel`、`/runs/{id}/retry` 和 `/runs/{id}/http-requests`。版本保存请求可指定 mode，校验使用 `?mode=simulate|live`；运行必须匹配冻结模式。取消等待确认，重试为新运行。字段、累计计次、重启中断与在线停止步骤见 [P5 指南](JOBS_AND_RELIABILITY.md)。
