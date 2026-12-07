# Novel Forge

配置驱动（`novel.config.json`）、全题材中性的 Antigravity 长篇小说写作插件：0-Token Python 引擎（`engine/ctx.py --help`）+ 原生 `run_workflow` 编排（`workflows/*.py`）+ 预算护栏 Hook（`hooks/budget_guard.py`）+ 像素编辑部 3D 实时工坊看板 MCP App（`mcp/workshop_mcp.py`）。

- 初始化：`python -X utf8 "<PLUGIN>/engine/ctx.py" init --project ./my-novel --title "书名" --protagonist "主角" --volumes 3`
- 校验配置：`python -X utf8 "<PLUGIN>/engine/ctx.py" validate-config --project ./my-novel`
- 运行仓库不变量测试：`python -X utf8 novel-forge/tests/test_invariants.py`
