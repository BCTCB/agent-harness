# Agent Harness Studio · 正式前端（P4）

从 `studio-demo` 的视觉与画布交互派生，使用原生 ES modules，不增加前端框架或运行依赖。应用、配置、版本、任务和工具证据均来自正式本地服务及 PostgreSQL；页面没有执行器、工具 handler 或本地模拟结果。

![正式画布](preview-editor.png)

## 启动

在仓库根目录，按 [服务与数据库指南](../docs/studio/SERVICE_AND_STORAGE.md) 准备 PostgreSQL 17 和服务端环境变量 `AGENT_HARNESS_DATABASE_URL`，然后执行：

```sh
python -m pip install -e '.[studio]'
python -m agent_harness.studio migrate
python -m agent_harness.studio serve --port 8321
```

打开 [工作台](http://127.0.0.1:8321/)。页面和 API 由同一个服务提供；不要用静态文件服务器单独打开本目录。wheel 已包含页面，安装后不需要 Node.js。

推荐路径：新建「工具节点示例」→ 点击题库节点配置参数 → 在角色库编辑规划师的工具授权 → 工具目录查看应用绑定 → 校验 → 保存版本 → 使用应用 → 选择草稿或版本 → 保持 `tools_learning_v1` 夹具并提交 → 查看两类工具实际参数、结果与计数。

当前示例实际执行 `5 + 8 + 2 = 15`，2 次模型夹具尝试、1 个 Agent 步骤、2 次工具调用。题库为固定模拟数据，求和执行服务端纯函数。这不代表内容质量审核通过。

![服务端执行结果](preview-result.png)

## 编辑与保存

- 开始节点管理输入字段；基础类型、默认值、枚举和范围用正式 JSON Schema 配置，复杂对象可编辑完整 Schema。
- Agent 复用角色、设置任务和结构化输入映射；`tool_mode=off` 可关闭内部工具循环。角色勾选授权前需先在工具目录建立应用绑定。
- 工具节点只选择服务端目录工具，参数支持固定 JSON 或结构化数据引用；工具结果 Schema 只读。
- 拖动组件、节点与画布；右侧端口连接节点，连线面板设置分支。缩放、平移、节点位置单独保存。
- 草稿和布局各有独立编辑号、串行自动保存与撤销。较晚返回的请求不会覆盖后续编辑。
- 保存失败会明确显示原因和字段位置，修改保留在当前页面。可修正、重试、导出配置，或明确放弃修改后重新读取服务端。未保存时关闭页面会触发浏览器提示；刷新不会自动恢复尚未保存的编辑。
- 版本保存经过服务端编译，保存版本不可变。可以比较版本、选择当前版本、恢复配置及布局到新草稿。
- 运行绑定不可变快照，切换来源清空结果。URL 中保留应用、来源和任务 ID，刷新重新从服务端读取。轮询失败显示错误，不以旧结果或空列表替代。

完整学习模板已支持程序检查、独立审核、0–3 次有限修订和精确批准交付；平台固定审核输出不可编辑。本阶段仅开放服务端模拟。真实模型、取消、完整恢复与 SSE 依赖后续阶段。旧演示格式迁移待 P6，正式导入只接受 v1 交换文件。

## 维护与验证

```sh
# 修改 studio-web 源码后更新安装包资源（无 npm 构建依赖）
python scripts/build_studio_web.py
python scripts/build_studio_web.py --check

# Node.js 24 的内置测试运行器，无额外 npm 安装
npm --prefix studio-web test

# 先启动连接独立测试库的正式服务，再用实际 Chrome 操作
STUDIO_URL=http://127.0.0.1:8324/ npm --prefix studio-web run test:browser
```

浏览器测试会在所选数据库创建验收应用与任务，需使用独立测试库。默认 Chrome 路径为 macOS 安装位置，可设置 `STUDIO_CHROME_PATH`；截图／报告默认写入忽略目录 `.verification/studio/P4/browser/`，可用 `STUDIO_BROWSER_OUTPUT` 修改输出位置。

目录划分：`src/api/` 为唯一 HTTP 访问层，`src/state/` 管理加载、编辑与并发保存，`src/features/model.js` 处理配置编辑，`src/app.js` 提供视图、交互和服务端任务轮询；`styles.css` 保留演示设计并扩展正式状态样式。构建结果位于 `src/agent_harness/studio/static/`，必须和源码同步提交。

实际验收与限制见 [实施记录](../docs/studio/IMPLEMENTATION_STATUS.md)。`studio-demo` 仍独立运行，其历史文件没有改动。

## 完整审核与修订

选择「完整学习审核模板」，默认 `learning_revise_v1` 会走 18→15 路径；也可选择直接通过、耗尽或审核拒绝。每版候选单独展示 ID／哈希、实际合计与上限、检查是否阻断模型、三项审核判断、原文依据、实际工具引用及批准凭据。只有服务端已确认成功的最终输出出现在交付数据中。

![候选、检查与批准](preview-review.png)

运行设置支持最多修订 0–3 次；修订和审核沿用同一任务预算。服务和数据库需先明确应用新增迁移。规则、工具证据和批准绑定的细节见 [审核指南](../docs/studio/WORKFLOW_REVIEW.md)。
