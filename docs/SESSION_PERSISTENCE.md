# SQLite 会话存储与恢复

第 06 步提供标准库 `sqlite3` 后端。默认仍使用内存存储；宿主明确传入 SQLite 数据文件路径即可持久化。
没有新增依赖、领域表、后台任务或 CLI。所有模型服务均由宿主注入，恢复不会自动切换成模拟模型。

## 保存、退出、恢复

以下代码放在异步函数中；`client` 是现有 Gemini / DeepSeek 或其他 `LLMClient` 实例。

```python
from agent_harness.conversation import (
    ConversationRuntime, RuntimeServices, SQLiteSessionStore, load_definition,
)

services = RuntimeServices({"default": client})
team = load_definition("/path/to/definitions/team.json", model_profiles=services.profile_names)
async with SQLiteSessionStore("/path/to/data/conversations.sqlite3") as store:
    async with ConversationRuntime(services, store=store) as runtime:
        session = await runtime.create_session(team)
        result = await runtime.respond(session.session_id, "第一条消息")
        saved_id = session.session_id  # 由宿主保留，用于以后恢复

# 以后重新启动宿主，重新注入模型服务；不需要原定义文件。
async with SQLiteSessionStore("/path/to/data/conversations.sqlite3") as store:
    async with ConversationRuntime(services, store=store) as runtime:
        session = await runtime.restore_session(saved_id)
        result = await runtime.respond(session.session_id, "结合之前的回答继续")
        export = await store.export_session(session.session_id)
        portable_json = export.model_dump_json(indent=2)
```

Runtime 关闭时取消活跃轮次、释放 Registry、自有客户端资源并将会话标为 closed，保留全部已保存数据。
随后关闭 store；Runtime 不代替宿主关闭注入的存储或共享客户端。上述嵌套顺序落实这一责任。
`restore_session()` 在新 Runtime 中通过同一 Factory 重建全部角色，然后将会话重新打开；
同一 Runtime 内重复初始化同一 session_id 会被拒绝。恢复不会新增轮次或调用模型。

恢复保留 session_id、agent_id、创建时间、定义哈希和历史。instance_id 重新生成，不恢复客户端、
连接池、活动调用栈或模型私有推理。缺少模型档案或 Factory 初始化失败，在重新打开会话前报错，
清理已创建的资源，允许宿主补齐服务后重试。

## 定义快照和版本

首次创建会话的同一事务中保存：完整 `ResolvedTeamSpec`、所有 `ResolvedAgentSpec`、
已读取的 Prompt 文本、角色描述、模型档案名称、上下文策略、协作边及运行限制。
这些字段是第 02 步编译后的实际执行定义；恢复不需要 `agents_dir` 或原来的文件引用。
本机 source 路径不写入数据库或导出。外部定义修改后，只有重新加载定义并创建的新会话使用新版本。

存储和恢复时重新计算每个 Agent 及 Team 的 SHA-256，沿用编译器的规范 JSON 算法，
检查角色唯一性、稳定排序、入口和接收方存在性，并核对独立 agent_specs 表及快照元数据。
结构错误、重复 JSON 键、未知字段、哈希不匹配或未知定义版本都在模型请求前拒绝。
恢复使用保存的 Prompt，不通过重读文件“修复”损坏快照。

版本边界分别为：

| 层次 | 当前版本 | 行为 |
| --- | --- | --- |
| SQLite 迁移 | `PRAGMA user_version = 1` | 空数据库在单个事务中建表；重复打开不重复迁移 |
| 快照容器 | `snapshot_version="1"` | 未知或缺失版本拒绝 |
| 定义 | `definition_version="1"`，Team/Agent 的 `schema_version="1"` | 所有层次逐一核对；未知版本拒绝 |
| 运行发行版 | `runtime_version` | 通过安装包元数据记录实际版本；兼容性以定义和存储版本决定 |
| 会话导出 | `export_version="1"` | 只导出明确的数据模型；当前不提供任意 JSON 导入或自动重放 |

原始 AgentSpec / TeamSpec 字段、默认值和两份定义 Schema 均未改变。
版本 0 仅接受没有表的数据库；已有未版本化数据库和未知迁移版本不会被覆盖或降级。
迁移异常会回滚 DDL 和版本号，关闭连接并释放文件锁，可修复环境后重新初始化。

## 表、事务和恢复语义

表仅包含通用框架数据：`sessions`、`definition_snapshots`、`agent_specs`、`turns`、
`agent_calls`、`messages`、`events`。外键及部分唯一索引保证每会话至多一个 running 轮次。
turns 用自增 sequence 确定历史顺序，不依赖 UUID 排序或 wall clock 的先后。

- 创建会话：快照、角色表、会话行和 session_created 事件一起提交。
- 开始轮次：running 状态、原始用户消息和 turn_started 事件在调用模型前提交。
  此时没有助手回复；存储拒绝时不发模型请求。
- 完成轮次：调用与协作消息、入口最终 reply、completed 状态和 turn_completed 事件一起提交。
  任一步失败都会回滚；只有提交成功后才向调用者返回成功结果。
- 失败和取消：保存 failed / cancelled、安全错误和已获得的诊断记录；reply 为空。
  失败提交路径去掉面向用户的最终 reply 消息，不发布部分结果或子角色回答。
  取消完成记录后继续传播 `CancelledError`。
- 最终提交失败时，Runtime 尝试保存 `storage_error` 失败终态；如果存储仍不可写则抛出存储错误，
  原 running 记录留待重启识别，不返回伪造成功。
- 打开数据库时，在一个短事务中将遗留 running 标为 interrupted，写入固定错误、结束时间和事件。
  已完成、失败、取消、中断的轮次保持原状；再次打开不会重复中断事件或最终回复。

调用/协作 trace 当前在终态事务中整体写入；模型等待期间没有逐调用检查点。
如果进程在提交前终止，遗留轮次保留起始记录，未提交的调用、消息、模型输出及调用次数不可恢复。
中断记录中的 model_calls 仅代表已持久化的已知次数（当前为 0），不能作为实际请求或计费次数。
恢复不重放中断、失败、取消或成功的模型请求；用户的下一条输入启动独立新轮次。
只有 completed 轮次进入正常用户历史；context.history=none 在恢复后继续执行。

events 是本存储的最小生命周期记录，只有 ID、类别、时间和会话/轮次引用；
第 08 步已增加独立的[统一元数据事件和追踪](EVENTS_AND_OBSERVABILITY.md)；
此表仍保留最小存储生命周期记录，不自动归档所有可选事件。

## 连接和文件所有权

构造 store 时同步打开连接并迁移、恢复。路径展开用户目录并规范化，缺少的父目录会创建。
每个连接只在创建它的线程使用，保留 sqlite3 的线程检查，并对跨线程调用给出固定错误。
异步方法内部执行短小的同步数据库操作，事务内没有 await，也不持有写事务等待模型网络请求。
SQLite 锁等待设为 0；外部写锁立即报告 storage_unavailable。慢磁盘操作仍可能阻塞所属事件循环，
本实现没有宣称支持跨线程共用连接或后台数据库执行。

同一个数据库文件同时只能由一个 store 管理；宿主应在该 store 上运行多个隔离会话。
数据库旁的 `.lock` 文件由进程持有非阻塞排他文件锁（Unix flock / Windows 字节锁），
阻止第二个服务把仍活跃的 running 轮次误标为 interrupted。进程退出会由操作系统释放锁。
close 不删除锁文件；删除文件可能破坏同一路径的锁身份。直接 sqlite3 只读查看仍可使用。
文件锁要求宿主使用支持该锁语义的本地文件系统。

`await store.aclose()` 幂等关闭连接并释放锁；不依赖垃圾回收完成关闭。
重复创建 store 必须先关闭旧 store。关闭后操作返回 store_closed，跨线程操作返回 store_wrong_thread。
SQLite 异常转换成固定 SessionStoreError，不包含底层 SQL、输入内容或凭据。

## 接口和导出

以下对象均可从 `agent_harness.conversation` 导入：

```python
SQLiteSessionStore(path: str | Path)
SQLiteSessionStore.schema_version == 1
await store.create_session(session: Session) -> None
await store.get_session(session_id: str) -> Session
await store.close_session(session_id: str) -> None
await store.reopen_session(session_id: str) -> Session
await store.list_sessions() -> tuple[Session, ...]
await store.begin_turn(turn: Turn) -> None
await store.finish_turn(turn: Turn) -> None
await store.get_turn(turn_id: str) -> Turn
await store.list_turns(session_id: str) -> tuple[Turn, ...]
await store.export_session(session_id: str) -> SessionExport
await store.aclose() -> None
await ConversationRuntime.restore_session(session_id: str) -> Session

DefinitionSnapshot(*, snapshot_version="1", definition_version="1", runtime_version: str, team: ResolvedTeamSpec)
DefinitionSnapshot.capture(team: ResolvedTeamSpec) -> DefinitionSnapshot
SessionEvent(*, event_id: int, session_id: str, turn_id: str | None = None, kind: str, created_at: AwareDatetime)
SessionExport(*, export_version="1", session_id: str, created_at: AwareDatetime, closed: bool,
              snapshot: DefinitionSnapshot, turns: tuple[Turn, ...], events: tuple[SessionEvent, ...])
```

SessionStore Protocol 和内存实现同步增加 reopen_session、list_sessions；原方法签名不变。
TurnStatus 增加 interrupted，失败状态仍要求错误和结束时间且没有 reply；正常 TurnResult 排除诊断 trace。
SQLite 的 begin_turn 只接受无 trace、model_calls=0 的初始 running 记录。

导出在单个读事务中获得一致视图，返回严格、冻结的 SessionExport，可用 model_dump_json() 序列化。
类型只允许定义、Prompt、模型档案名称、对话和框架诊断；没有服务、API Key、环境变量或客户端字段。
注入客户端的凭据及异常详情不会被写入；对话和 Prompt 仍按用户提供的内容原样保存，
宿主不应把凭据放进这些正文。没有实现通用正文敏感信息识别或加密。

第 07 步 [CLI](CLI.md) 已提供恢复、列表、导出和调用诊断；第 08 步补充元数据事件与安全失败定位。
