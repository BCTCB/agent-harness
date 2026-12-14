# 工作流配置契约 v1（P0）

正式工作流使用 `agent_harness.workflow`。原 `AgentSpec`、`TeamSpec`、定义版本、CLI 和对话存储的含义不变。`studio-demo` 继续使用原浏览器演示格式；正式页面在后续阶段接入这里的配置契约。

## 使用

在 Python >=3.10 环境安装可选的工作流依赖；现有核心依赖不增加数据库或网页服务：

```sh
python -m pip install -e '.[workflow]'
```

```python
from pathlib import Path
from agent_harness.workflow import (
    builtin_tool_catalog, load_workflow_app, parse_config,
    validate_instance, WorkflowValidationError,
)

catalog = builtin_tool_catalog()
app = load_workflow_app(
    Path("docs/studio/examples/learning.workflow.json").read_text(encoding="utf-8"),
    catalog=catalog,
)
config = app.application.config
validate_instance(config.schemas["task_input"], {
    "topic": "分数加减法", "level": "通分容易出错", "duration": 15,
})

try:
    parse_config(config.model_dump(mode="json"), catalog=catalog, mode="live")
except WorkflowValidationError as exc:
    print([issue.model_dump(mode="json") for issue in exc.issues])
    # question_bank 仅支持 simulate，live 预检返回 unsupported_tool_mode。
```

`load_workflow_app` 接受 UTF-8 JSON 文本或 bytes，限制 2 MiB，拒绝重复键和非有限数字。`parse_workflow_app` 接受已经解码的完整交换对象；`parse_config` 接受独立配置对象。入口返回类型对象，失败抛 `WorkflowValidationError`，没有模型、数据库、工具调用或运行成功状态。

`AppConfigSpec.model_validate` 等 Pydantic 方法只负责形状与字段类型。**正式接入使用上述解析入口**，同时执行 Schema 子集、声明名称、基础字段引用、工具版本和参数校验。目录由服务端通过 `parse_tool_catalog` 或 `builtin_tool_catalog` 提供，不从应用导入内容中接受目录。

## 对象与稳定字段

| 接口 | 含义 |
| --- | --- |
| `WorkflowAppSpec` | `format_version="1"`、`kind="agent-harness-workflow-app"`、application |
| `ApplicationSpec` | name、description、config、独立 editor_layout |
| `AppConfigSpec` | `app_schema_version="1"`、roles、schemas、`tools_schema_version="1"`、tool_bindings、workflow、execution |
| `RoleSpec` | id、name、prompt、model_profile、max_context_chars、allowed_tools |
| `WorkflowSpec` | `workflow_schema_version="1"`、entry_node、nodes、edges、revision_regions |
| `NodeSpec` | start / agent / tool / condition / end 的封闭判别联合 |
| `AgentNodeSpec` | generate / review 子联合；review 必须指定修订区域与平台审核 Schema |
| `EdgeSpec` | id、source、target、next / pass / revise / reject / feedback |
| `RevisionRegionSpec` | 初稿引用、审核／条件／修订节点、反馈边、0–3 次修订、审核指令和检查规则 |
| `SumLteCheckSpec` | 有限数组路径、数值路径、报告总计路径、上限引用、required |
| `EditorLayout` | 节点坐标、viewport；执行节点不接受 x/y 等布局字段 |
| `WorkflowIssue` | code、message、node_id、edge_id、field_path、retryable |

角色名和节点 ID 没有模板业务分支。[自定义文案配置](examples/custom-role.workflow.json) 使用 editor / compose / text_stats，和两个原示例走同一解析路径。P0 保留原示例结构与全部修订目标。

错误 `field_path` 是 RFC 6901 JSON Pointer，`~`、`/` 分别转义为 `~0`、`~1`。独立配置错误例如 `/workflow/nodes/1/task`；完整交换文件错误带 `/application/config` 前缀。错误不包含 Pydantic 内部联合标签。结构或字段错误可以同时携带 node_id / edge_id，供编辑器定位。

## 引用与工具参数

引用为以下三类，path 必填，空数组表示整个对象：

```json
{"source":"input","path":["duration"]}
{"source":"node","node_id":"compose","path":["text"]}
{"source":"revision","region_id":"delivery","slot":"candidate","path":[]}
```

修订槽位为 candidate、feedback、approved_candidate。槽位声明不允许前端写入候选或批准；实际值与来源由 P4 运行时维护。

路径最多 8 段，支持对象字段与 0–1023 的数组索引；索引还需小于来源 Schema 的 maxItems。引用不是点分字符串，不接受 `*`、方括号、花括号表达式或代码。数组字段投影显式写成：

```json
{
  "source":"node",
  "node_id":"generate",
  "path":["sections"],
  "projection":{"kind":"array_field","path":["minutes"]}
}
```

这只投影已声明的有限数组元素字段，不筛选、不计算、不改变元素数量。运行时访问实际元素、路径作用域和首次／修订执行绑定属于 P1/P4。

工具节点 arguments 的值直接使用以上引用，或 `{"source":"literal","value":3}`，不额外套 reference 包装。固定值是真正的 JSON，支持数组、对象、布尔值和 null；最终必须符合对应目录参数 Schema。工具节点仅保存 tool_id，版本从应用 ToolBindingSpec 读取，结果 Schema 从服务端目录读取，不接受节点覆盖。

角色 allowed_tools 默认为空；节点 tool_mode 必填，为 auto / off。未绑定工具的授权、重复授权、未知版本、未启用的显式工具节点、缺失／额外参数、固定参数类型与范围、引用参数根类型错误会在入口定位。关闭绑定可保留角色授权；实际可见工具交集、运行身份与调用时再次授权由 P1 实现。P0 不授予任何工具执行能力。

工具目录元数据版本 `catalog_schema_version="1"`，每项包含固定 version、说明、参数／结果 Schema、read_only=true、supported_modes。内置版本均为 `"1"`：question_bank 仅 simulate；sum_minutes、text_stats 声明 simulate/live。目录继承演示工具的结构并明确 questions 最多 5 项，P0 **仅提供元数据**，handler 与超时执行由后续阶段注册。

## Schema 子集和预算

输入及生成输出 Schema 根均为 object；文本放 text 字段。支持 object、有限 array、string、integer、number、boolean、enum、title / description / default，以及 minLength / maxLength、minimum / maximum、minItems / maxItems。每个 array 必须声明 maxItems，最大 1024；嵌套最多 8 层。对象 properties 必填，required 默认空，additionalProperties 默认 false 并在导出时显式保留。

拒绝远程／本地 `$ref`、`$defs`、递归、组合 Schema、正则、format、未支持关键字、开放对象和类型联合。required 必须是唯一且存在的属性，枚举／默认值必须符合 Schema，范围不能颠倒。default 仅供表单参考，实例验证不会自动填值。`platform.*` 是服务端保留 Schema ID，应用不得覆盖；`platform.review_result.v1` 当前固定 verdict 与 feedback 引用字段，完整审核适配与证据已由 P4 实现，见 [审核指南](WORKFLOW_REVIEW.md)。

标准实例验证由 jsonschema 的 Draft202012Validator 执行，使用同一份规范化 Schema。配置 JSON Schema 的递归 `$defs` 只用于描述这个可嵌套的配置类型，**不代表允许用户 Schema 引用或无限深度**。生成的 JSON Schema 负责结构；跨字段规则、深度、名称解析、授权等仍由服务端解析入口校验。

执行策略：模型尝试默认 8（1–32），工具调用默认 8（0–32），任务期限默认 60 秒（1–300），工具超时默认 10 秒（1–300），格式恢复默认 0（0–1）；require_approval 必填。工具实际超时取配置与任务剩余期限的较小值，P0 不执行计时或预算扣减。角色上下文默认 24000（1–64000）；节点最多 64，连线最多 128。每项修订区域单独声明次数，无额外全局修订预算。

## 生成前后端共用的 Schema

唯一类型源是 Python 契约；下面四份文件分别用于完整交换文件、独立配置、服务端目录响应与单条错误。仓库根 schemas 和 Python 包内各有一份，网页可消费根文件，无需维护第二套手写类型。

```sh
python -m agent_harness.workflow.export_schemas
python -m agent_harness.workflow.export_schemas --output src/agent_harness/workflow/schemas
python -m agent_harness.workflow.export_schemas --check
python -m agent_harness.workflow.export_schemas --check-packaged
```

- `schemas/workflow-app.schema.json`
- `schemas/workflow-config.schema.json`
- `schemas/workflow-tool-catalog.schema.json`
- `schemas/workflow-error.schema.json`

P1 已增加无反馈环工作流的图校验、所有入路引用可用性、嵌套工具参数类型兼容、节点出口、编译及注入客户端执行，见 [WORKFLOW_RUNTIME.md](WORKFLOW_RUNTIME.md)。P4 已实现修订区域结构、检查规则执行、审核适配、候选来源与精确交付，见 [审核指南](WORKFLOW_REVIEW.md)。P0 解析通过仍只表示契约与本地检查通过；执行前必须调用 compile_workflow，不能把解析结果当作可执行计划或获批结果。
