# 任务、累计额度与重连（P5）

P5 将任务受理、取消、期限、累计额度与调用证据统一到 PostgreSQL。正式页面通过 SSE 读取已提交事件，再查询任务和执行证据。真实接入代码可用，但默认停止；本轮没有请求真实供应商。

## 升级与体验

先停止旧 worker，保留原数据库，明确执行迁移后再启动。`003_reliability.sql` 随包安装；已应用的 001／002 文件及其校验和不变。普通启动不自动迁移。

```sh
python -m pip install -e '.[studio]'
# 服务端设置 AGENT_HARNESS_DATABASE_URL，指向现有 PostgreSQL 17 平台库。
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
```

打开 [工作台](http://127.0.0.1:8321/)，新建「自定义角色文案」应用，填写 message，选择「延迟 3 秒」夹具后提交。可在运行中点击取消，等待确认；再点击「使用原快照重试」，会创建新任务。刷新 URL 对应任务只重新读取；关闭页面或事件断线不会取消任务。顶部「累计额度」读取两种模式的实际消耗与调整历史。

`slow_schema_v1` 的延迟发生在服务端受控模型客户端中，用于复现取消／重连；没有浏览器计时器伪造执行。模拟任务不会产生供应商 HTTP。

## 受理、终态与用户重试

- `POST /api/v1/runs` 需要 `Idempotency-Key`。唯一范围为 application_id + key；规范化完整请求生成 SHA-256。相同键和请求返回原任务，相同键不同内容返回 409。
- 数据库 `admission_state` 行锁串行核对幂等和活跃容量，随后同事务冻结来源、插入 accepted 任务及事件。默认最多两个活跃任务，满额为 429，无长期队列。
- 接受时持久化 `deadline_at`，整体期限包含受理后的等待和所有节点、恢复尝试、工具与审核。工具默认 10 秒，实际期限取单工具配置和任务剩余时间的较小值。
- `POST /runs/{id}/cancel` 先提交取消标记，停止后续受理并中断当前协程，等待终态提交后返回。完成和取消锁定同一任务行，先提交的终态保留；完成已经提交时取消返回 completed，不能把已完成任务改为 cancelled。
- 取消标记先提交时，最终成功提交会改为 cancelled，不交付 output 或 approval_id。超时为 failed / deadline_exceeded。尚未确认的模型／工具记录与 HTTP 在同一终态事务结清为中断／未知，不退还额度。
- `POST /runs/{id}/retry` 也需要幂等键。原任务必须终态；新 run_id 设置 `retry_of`，沿用原版本／预览、模式、夹具和输入，重新核对实际档案、授权、容量及累计余额。编辑当前草稿不会改变这次重试。

页面区分「重发未确认的提交」与「重试已结束的任务」，保留各自的幂等键。未获得原提交结果时不要解除锁定后盲目再提交；先在运行记录核对。刷新不重发业务 POST，但不会恢复未提交的表单内容或尚未确认提交的页面内标识。

## 累计额度的原子边界

`studio.budget_accounts` 为 simulate、live 各保存一组模型与工具累计上限、已受理次数、编辑号和时间。首次明确迁移统计已有计次记录，simulate 上限为 max(10000, 已消耗)，live 上限为已有消耗（新库为零）。重启不会建新账户或清零。

每次模型尝试或工具受理遵循固定锁顺序：**任务行 → 对应累计账户行**。在一个短事务里核对活动状态、取消标记、整体期限、任务与累计余额，增加两个计数，插入调用记录并分配事件序号；提交后才执行客户端／handler。网络和 handler 不占用业务事务。

账户额度耗尽时仅保存 charged=false、ordinal=0 的 rejected 记录，不执行，也不增加任一计数。已受理的权限失败、模型错误、协议恢复、工具超时、取消和未知结果均计次；没有自动退还或重发。独立节点、内部工具循环、修订与审核共享同一任务和累计账户。

| API（前缀 `/api/v1`） | 用途 |
| --- | --- |
| `GET /budget-accounts` | 实际上限、累计消耗和 edit_version |
| `PUT /budget-accounts/{simulate或live}/limit` | 明确调整累计总上限，不修改消耗 |
| `GET /budget-accounts/{id}/changes` | 不可变调整历史 |

调整请求为 `{"edit_version":1,"model_limit":10000,"tool_limit":10000,"authorization":"本次调整依据或编号"}`。编辑号冲突或上限低于实际消耗返回 409；请求中的 authorization 保存为非秘密 `authorization_ref`，不要填写密钥。账户读取失败或缺失会失败，不当作零消耗，也不自动创建替代账本。

这套平台累计账户与原对话／在线验收文件账本分开。没有迁移、清空或给旧账本增加额度。提高 live 上限本身不解除在线停止状态。

## SSE、查询与服务重启

```http
GET /api/v1/runs/{id}/events?after=0
Accept: text/event-stream
Last-Event-ID: 12
```

不带 SSE Accept 时仍返回 JSON 事件列表。有效游标取 after 与 Last-Event-ID 的较大值；负数／非法值拒绝，超过当前已提交序号返回 409。

每个任务的 `runs.sequence` 在事件所在事务内更新，`run_events(run_id,sequence)` 唯一；回滚不占号，不使用全局 sequence 冒充提交顺序。SSE 只发送 kind、status、身份、时间和必要元数据，没有模型正文、凭据或浏览器可执行命令。事件按序重放，`event: end` 表示终态事件已提交。空闲时心跳，数据库失败明确发送 stream-error。

前端使用原生 EventSource 重连并携带 Last-Event-ID，重复事件忽略，事件变化／序号间隙触发只读查询，不在事件流中拼接交付结果。查询按页面代次丢弃旧响应；网络失败显示「最后已确认的记录」，不会把旧结果宣称为新终态。存储错误关闭流并提供手动重新连接。刷新从 URL 恢复任务，再查询 PostgreSQL；没有业务请求自动重发。

调度器仍由专用 PostgreSQL 会话的 advisory lock 持有，不使用连接池连接续锁。取得归属之后才将遗留 accepted / running 核对为 interrupted，待确认调用／HTTP 标记未知，已消耗不变。失去归属会停止新任务和后续调用，不静默重建锁。重启不恢复 Python 调用栈，不重跑工具 handler，不补发模型请求；用户明确重试才创建新任务。

## 实际档案、预检与在线停止

`POST /applications/{id}/preflight` 请求包含 source 与 mode，检查冻结计划、真实模型档案和客户端、工具固定版本／模式、累计账户和在线授权；它不会执行模型或工具。校验与保存版本分别支持 mode 查询参数／请求字段，保存为 live 不代表可以运行。运行模式必须与版本相同。

档案 `default` 仅模拟；已配置的 `deepseek`、`gemini` 使用原公共结构化客户端，描述包含真实 model、固定参数与输出能力。未配置、模式不符、旧动作客户端、档案改变或 handler 缺失会明确拒绝；不自动更换模型或切换模拟。question_bank 仍为 mock-only，live 绑定在预检／编译时拒绝。

默认环境：

```sh
AGENT_HARNESS_STUDIO_LIVE_ENABLED=false
AGENT_HARNESS_STUDIO_LIVE_AUTHORIZATION=
```

只有用户另行明确恢复并限定预算后，才可由服务端配置在线开关、非秘密授权依据、供应商环境和持久化 live 上限。页面不能提交密钥或解除服务器授权。当前阶段未执行这些在线操作。

真实客户端共用 `RecordedTransport`：只接受已提交模型尝试的上下文、有效调度归属、活动 live 任务和注册的 HTTPS 供应商端点，关闭自动重定向和底层 HTTP 重试。每个逻辑尝试最多一条 HTTP 受理记录；显式协议恢复会创建新的模型尝试与 HTTP 记录。

| 记录 | 含义 |
| --- | --- |
| model-attempts | 已受理的逻辑模型尝试，包含夹具，不等同于供应商请求 |
| http-requests | 本进程向传输层交出的 HTTP；保留请求 ID、尝试 ID、脱敏 endpoint、响应码及完成／未知状态 |
| usage | 供应商实际返回的用量，没有则为 null；不推算 token、价格或账单 |

HTTP 在交给传输层之前持久化 started；提交与物理发送间的进程崩溃可能无法判断是否送达，此时为 unknown，不能宣称供应商确实收到或没有收到。P5 之前的任务没有 HTTP 记录，页面显示「已记录 HTTP」，不倒推历史物理请求数。取消协程也不保证供应商／同步线程已经停止；结果未知照常保留计次。

## 实际验证与边界

使用独立 PostgreSQL 17 库，不能指向日常平台库：

```sh
export AGENT_HARNESS_STUDIO_TEST_DATABASE_URL='postgresql://测试用户:测试密码@127.0.0.1:5432/独立测试库'
LANGFUSE_TRACING_ENABLED=false python -m unittest discover -s tests -p test_studio_reliability.py -v
LANGFUSE_TRACING_ENABLED=false python -m unittest discover -s tests
npm --prefix studio-web test
# 另起连接独立浏览器测试库的服务：
STUDIO_URL=http://127.0.0.1:8325/ npm --prefix studio-web run test:browser
```

可靠性检查使用实际 PostgreSQL 锁、两个独立连接、实际本地 HTTP／SSE；供应商适配通过本地 MockTransport 检查请求、错误输出、未知用量和异常，不发往外网。测试仅在独立测试账户上明确调整上限，保留累计消耗与调整记录。

本地单用户、单 worker 边界不变。未验证真实供应商／内容质量、Python 3.10 解释器、Docker、公网／多用户、跨浏览器、数据库备份恢复。P6 的旧演示迁移和打包收尾仍需另行授权。实际数量、修复和证据见 [实施记录](IMPLEMENTATION_STATUS.md)。
