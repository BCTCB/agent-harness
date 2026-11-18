# 独立 wheel 安装验收

- 独立源码目录：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness`。
- wheel：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness/dist/agent_harness-0.1.0-py3-none-any.whl`。
- 源码压缩包：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness/dist/agent_harness-0.1.0.tar.gz`（包括源码、README、测试、JSON 夹具和两个示例）。
- 新虚拟环境：`/private/tmp/agent-harness-wheel-acceptance.XveM67/.venv`。
- 测试目录：`/private/tmp/agent-harness-wheel-acceptance.XveM67/run`，未复制 `src/`。
- 实际导入路径：`/private/tmp/agent-harness-wheel-acceptance.XveM67/.venv/lib/python3.13/site-packages/agent_harness/__init__.py`。
- 新环境没有 editable 安装，未设置 PYTHONPATH；示例和完整测试均使用 `-I`。
- wheel 中 21 个 Python 模块与新环境已安装文件逐字节一致，测试同时校验分发包 RECORD 的 SHA-256。
- 复制了 16 个测试/夹具文件和 2 个示例文件；与独立源码副本的内容哈希一致。
- README 内嵌的最小示例与 `examples/minimal.py` 完全一致；wheel 元数据及源码压缩包中的 README 也已核对。

## 实际安装与运行命令

构建环境中执行：

```sh
python3 -m venv .build-venv
. .build-venv/bin/activate
python -m pip install build
python -m build --wheel --sdist
```

随后创建源码之外的新环境，复制 wheel、tests/（包括 fixtures/）、examples/ 和 README 后执行：

```sh
python3 -m venv /private/tmp/agent-harness-wheel-acceptance.XveM67/.venv
cd /private/tmp/agent-harness-wheel-acceptance.XveM67/run
. /private/tmp/agent-harness-wheel-acceptance.XveM67/.venv/bin/activate
unset PYTHONPATH PYTHONHOME
export TMPDIR="/private/tmp/agent-harness-wheel-acceptance.XveM67/tmp"
export PIP_CACHE_DIR="/private/tmp/agent-harness-wheel-acceptance.XveM67/cache"
/private/tmp/agent-harness-wheel-acceptance.XveM67/.venv/bin/python -m pip install /private/tmp/agent-harness-wheel-acceptance.XveM67/agent_harness-0.1.0-py3-none-any.whl
python -I -c 'import agent_harness; print(agent_harness.__file__)'
LANGFUSE_TRACING_ENABLED=false /private/tmp/agent-harness-wheel-acceptance.XveM67/.venv/bin/python -I examples/minimal.py
python -I -m unittest discover -s tests -q
python -m pip check
```

完整的从复制开始的可复现步骤见 [README](../README.md)。安装 wheel 时没有使用 `--no-deps`，新环境中的运行时依赖由 pip 根据 wheel 元数据安装。

## 最小示例输出

```json
{
  "reply": "3 * 2 = 6",
  "classification": "ok",
  "steps": [
    "input_review",
    "tool",
    "draft",
    "output_review",
    "result"
  ]
}
```

## 离线测试摘要

```text
----------------------------------------------------------------------
Ran 169 tests in 1.263s

OK
```

No broken requirements found.

- 原有 168 项回归保留，新增最小示例完整执行顺序验收，共 169 项。
- 安装验收测试已从仅接受 editable 改为分别严格校验开发安装与普通 wheel 安装；复制到临时目录时拒绝 editable 依赖。
- 原有结构化草稿、预算、撤回、取消、工具授权和并发隔离测试全部在同一 wheel 安装上运行。
- 核心运行模块未因本次安装验收改变；修改范围为 README、最小示例、安装测试和打包元数据/清单。

## 交付哈希

- wheel SHA-256：`175f5ef6b947b358c9cd7ebc219ec59539b599438e7a20180193e61a86e73f9e`。
- 源码包 SHA-256：`d17ca9d107db2faebfc499e5858f7691fa017fffa1afc4c7b61a6493f5dbc9cf`。

[安装日志](wheel-install.log) · [完整测试日志](wheel-unittest.log) · [依赖快照](wheel-dependencies.txt) · [机器可读记录](wheel-acceptance.json)
